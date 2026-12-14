// Bearer-token verification against Duo Single Sign-On (OAuth 2.1 / OIDC).
//
// Duo SSO's "MCP SSO" application is the authorization server the MCP client talks to (it handles
// dynamic client registration and MFA); this Worker is only a resource server. It verifies the RS256
// JWT locally against Duo's JWKS, checks issuer / expiry / audience, and — when the Duo app's
// confidential client credentials are configured — confirms with token introspection that the
// token has not been revoked. Results are cached per token for up to 5 minutes.
//
// Duo's access tokens carry no email claim, so without introspection the email comes from Duo's /userinfo
// endpoint. That call used to happen on every cold isolate and its failures were swallowed: a 429 or 5xx from Duo
// left the email empty, the session was shown only access_denied, and the empty result was cached for 5 minutes.
// Now: a 5xx, network error or timeout on /userinfo is retried once (a 429 never is, and after one this isolate stops
// asking Duo until the Retry-After has passed); a looked-up identity is kept (when the Worker gives a store) for the
// token's lifetime, used directly for 5 minutes and after that, up to 15 minutes, only while Duo can't be asked; and
// if Duo can't say who the token belongs to and nothing usable is stored, we throw IdentityUnavailableError so the
// caller answers "try again" instead of "not on the allow list". A 401 from /userinfo means Duo rejects the token: an
// ordinary auth failure, remembered for a minute so a rejected token can't keep hitting Duo.


export interface DuoSsoEnv {
  DUO_SSO_ISSUER: string;
  DUO_SSO_CLIENT_ID?: string;
  DUO_SSO_CLIENT_SECRET?: string;
}

/** Duo could not tell us whose token this is right now (429, 5xx or network error on /userinfo). Not an auth failure. */
export class IdentityUnavailableError extends Error {
  /** How long Duo asked us to wait, when it said (seconds). */
  readonly retryAfterSeconds?: number;
  /** Duo answered 429: it is limiting the whole app, not just this token. */
  readonly rateLimited: boolean;
  constructor(message: string, retryAfterSeconds?: number, rateLimited = false) {
    super(message);
    this.name = "IdentityUnavailableError";
    this.retryAfterSeconds = retryAfterSeconds;
    this.rateLimited = rateLimited;
  }
}

/** Who a token belongs to, as Duo's /userinfo said, and when it said so (ms since epoch). */
export interface StoredIdentity {
  email: string;
  name?: string;
  at?: number;
}

/**
 * Where looked-up identities are kept across isolates. The Worker supplies it; values must be tamper-evident
 * (ninja-mcp seals them with AES-GCM), because what comes back decides the allow-list check.
 */
export interface IdentityStore {
  get(key: string): Promise<StoredIdentity | null>;
  put(key: string, value: StoredIdentity, ttlSeconds: number): Promise<void>;
}

/** Key prefix for identity entries. Keys are `duo-id:<sha256(resource|token)>` and expire with the token. */
export const IDENTITY_KV_PREFIX = "duo-id:";

/** userinfo tuning (tests shorten the sleep). */
export const userinfoTiming = {
  /** Attempts for a 5xx or network error. A 429 is never retried here: the client retries after Retry-After. */
  attempts: 2,
  retryDelayMs: 300,
  /** After a failed lookup, don't ask Duo again for this token in this isolate for at least this long. */
  minBackoffSeconds: 5,
  maxBackoffSeconds: 600,
  /**
   * A stored identity younger than this is used without asking Duo (same window as the in-memory cache). An older one
   * is used only when Duo can't be asked (429, 5xx, network), so a revoked session is still noticed within minutes.
   */
  freshSeconds: 300,
  /** An older stored identity is a fallback during a Duo outage for at most this long after Duo gave it. */
  staleSeconds: 900,
  /** A token Duo rejected is answered 401 from memory for this long. */
  rejectedSeconds: 60,
  /** Give up on a /userinfo call that hasn't answered after this long (counts as a network error). */
  timeoutMs: 4000,
  sleep: (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)),
};

export interface AuthInfo {
  sub: string;
  email?: string;
  name?: string;
  scopes: string[];
  exp: number;
}

const jwksCache = new Map<string, { at: number; keys: JsonWebKey[] }>();
const tokenCache = new Map<string, { info: AuthInfo; until: number }>();
/** Tokens whose /userinfo lookup just failed in this isolate: don't ask Duo again until `until`. */
const lookupBackoff = new Map<string, { until: number; message: string }>();
/** Tokens Duo's /userinfo rejected (401) in this isolate: answer 401 from memory instead of asking Duo again. */
const rejected = new Map<string, number>();
/** After a 429, Duo is rate limiting the whole app: no /userinfo calls from this isolate until then (ms since epoch). */
let rateLimitedUntil = 0;

function remember<V>(map: Map<string, V>, key: string, value: V): void {
  map.delete(key); // re-insert at the end so the size cap drops the oldest
  map.set(key, value);
  if (map.size > 500) map.delete(map.keys().next().value!);
}
const enc = new TextEncoder();

function b64urlToBytes(s: string): Uint8Array {
  const padded = s.replace(/-/g, "+").replace(/_/g, "/").padEnd(s.length + ((4 - (s.length % 4)) % 4), "=");
  const bin = atob(padded);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}
const b64urlJson = <T = any>(s: string): T => JSON.parse(new TextDecoder().decode(b64urlToBytes(s)));

async function getJwks(issuer: string, force = false): Promise<JsonWebKey[]> {
  const c = jwksCache.get(issuer);
  if (!force && c && Date.now() - c.at < 60 * 60e3) return c.keys;
  const r = await fetch(`${issuer}/jwks`, { headers: { Accept: "application/json" } });
  if (!r.ok) throw new Error(`JWKS fetch failed (${r.status})`);
  const { keys } = (await r.json()) as { keys: JsonWebKey[] };
  jwksCache.set(issuer, { at: Date.now(), keys });
  return keys;
}

async function sha256Hex(s: string): Promise<string> {
  const d = await crypto.subtle.digest("SHA-256", enc.encode(s));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function verifyJwt(token: string, issuer: string, resource?: string): Promise<Record<string, any>> {
  const parts = token.split(".");
  if (parts.length !== 3) throw new Error("token is not a JWT");
  const header = b64urlJson<{ alg: string; kid?: string }>(parts[0]);
  if (header.alg !== "RS256") throw new Error(`unsupported alg ${header.alg}`);

  let keys = await getJwks(issuer);
  let jwk = keys.find((k: any) => k.kid === header.kid);
  if (!jwk) {
    keys = await getJwks(issuer, true); // key rotation
    jwk = keys.find((k: any) => k.kid === header.kid);
  }
  if (!jwk) throw new Error("no matching signing key");

  const key = await crypto.subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
  const ok = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, b64urlToBytes(parts[2]), enc.encode(`${parts[0]}.${parts[1]}`));
  if (!ok) throw new Error("bad signature");

  const claims = b64urlJson<Record<string, any>>(parts[1]);
  const now = Math.floor(Date.now() / 1000);
  if (claims.iss !== issuer) throw new Error("wrong issuer");
  if (typeof claims.exp !== "number" || claims.exp <= now) throw new Error("token expired");
  if (typeof claims.nbf === "number" && claims.nbf > now + 60) throw new Error("token not yet valid");

  // Audience: if the token names resource URLs (RFC 8707), one of them must be this server.
  if (resource) {
    const auds = (Array.isArray(claims.aud) ? claims.aud : [claims.aud]).filter((a: unknown) => typeof a === "string" && /^https?:\/\//.test(a));
    if (auds.length && !auds.some((a: string) => a.replace(/\/$/, "") === resource)) {
      throw new Error("token audience is a different resource");
    }
  }
  return claims;
}

async function introspect(token: string, issuer: string, clientId: string, clientSecret: string): Promise<any> {
  const r = await fetch(`${issuer}/token_introspection`, {
    method: "POST",
    headers: { Authorization: `Basic ${btoa(`${clientId}:${clientSecret}`)}`, "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ token, token_type_hint: "access_token" }),
  });
  if (!r.ok) throw new Error(`introspection failed (${r.status})`);
  return r.json();
}

function retryAfterSeconds(res: Response): number | undefined {
  const h = res.headers.get("Retry-After");
  if (!h) return undefined;
  const secs = Number(h);
  if (Number.isFinite(secs)) return Math.max(0, secs);
  const at = Date.parse(h);
  return Number.isFinite(at) ? Math.max(0, (at - Date.now()) / 1000) : undefined;
}

/** Look the token's identity up at Duo's /userinfo. Returns no email when Duo answers but names none. */
async function userinfo(issuer: string, token: string): Promise<{ email?: string; name?: string }> {
  let r: Response | undefined;
  let lastError = "";
  for (let attempt = 1; attempt <= userinfoTiming.attempts; attempt++) {
    try {
      r = await fetch(`${issuer}/userinfo`, {
        headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
        signal: AbortSignal.timeout(userinfoTiming.timeoutMs),
      });
    } catch (e) {
      r = undefined;
      lastError = `unreachable (${e instanceof Error ? e.message : String(e)})`;
    }
    if (r && !(r.status >= 500)) break;
    if (r) {
      lastError = `answered HTTP ${r.status}`;
      try {
        await r.body?.cancel();
      } catch {}
    }
    if (attempt < userinfoTiming.attempts) {
      console.warn(`duo-auth: userinfo ${lastError} on attempt ${attempt}, retrying`);
      await userinfoTiming.sleep(userinfoTiming.retryDelayMs);
    }
  }
  if (!r || r.status >= 500) {
    console.warn(`duo-auth: userinfo ${lastError}`);
    throw new IdentityUnavailableError(`Duo userinfo ${lastError}`);
  }
  if (r.status === 429) {
    const ra = retryAfterSeconds(r);
    try {
      await r.body?.cancel();
    } catch {}
    console.warn(`duo-auth: userinfo answered HTTP 429${ra !== undefined ? ` (Retry-After ${ra}s)` : ""}`);
    throw new IdentityUnavailableError("Duo userinfo answered HTTP 429 (rate limited)", ra, true);
  }
  if (r.status === 401) {
    // Duo rejects this token (e.g. a revoked session): an ordinary auth failure, so the client signs in again.
    console.warn("duo-auth: userinfo rejected the token (HTTP 401)");
    try {
      await r.body?.cancel();
    } catch {}
    throw new Error("Duo userinfo rejected the token (HTTP 401)");
  }
  if (!r.ok) {
    // e.g. 403 insufficient_scope: signing in again wouldn't help, so this ends as access_denied (no email), as before.
    console.warn(`duo-auth: userinfo answered HTTP ${r.status}; treating the token as having no email`);
    try {
      await r.body?.cancel();
    } catch {}
    return {};
  }
  let u: any;
  try {
    u = await r.json();
  } catch {
    console.warn(`duo-auth: userinfo answered HTTP ${r.status} with a body that is not JSON (${r.headers.get("Content-Type") ?? "no content-type"}); check DUO_SSO_ISSUER if this persists`);
    throw new IdentityUnavailableError("Duo userinfo answered with a body that is not JSON");
  }
  const email = typeof u?.email === "string" && u.email ? u.email : typeof u?.user === "string" && u.user ? u.user : undefined;
  if (!email) console.warn("duo-auth: userinfo named no email for this token");
  return { email, name: typeof u?.name === "string" ? u.name : undefined };
}

/**
 * Verifies the bearer token and works out who it belongs to.
 * `identityStore` (optional) keeps looked-up identities across isolates for the token's lifetime.
 * Throws IdentityUnavailableError when the token is valid but Duo can't say whose it is right now.
 */
export async function authenticate(token: string, env: DuoSsoEnv, resource?: string, identityStore?: IdentityStore): Promise<AuthInfo> {
  const issuer = env.DUO_SSO_ISSUER.replace(/\/$/, "");
  const cacheKey = await sha256Hex(`${resource ?? ""}|${token}`);
  const cached = tokenCache.get(cacheKey);
  if (cached && cached.until > Date.now()) return cached.info;

  const claims = await verifyJwt(token, issuer, resource);
  let scopes = String(claims.scope ?? "").split(" ").filter(Boolean);
  let email: string | undefined = typeof claims.email === "string" ? claims.email : undefined;
  let name: string | undefined = typeof claims.name === "string" ? claims.name : undefined;

  if (env.DUO_SSO_CLIENT_ID && env.DUO_SSO_CLIENT_SECRET) {
    const i = await introspect(token, issuer, env.DUO_SSO_CLIENT_ID, env.DUO_SSO_CLIENT_SECRET);
    if (!i.active) throw new Error("token revoked");
    if (i.scope) scopes = String(i.scope).split(" ").filter(Boolean);
    email ??= i.username;
  }

  const storeKey = `${IDENTITY_KV_PREFIX}${cacheKey}`;
  let stored: StoredIdentity | null = null;
  /** In-memory cache limit for this result (ms since epoch); the default is 5 minutes. */
  let cacheUntil = Date.now() + 5 * 60e3;
  if (!email) {
    const rejectedUntil = rejected.get(cacheKey);
    if (rejectedUntil && rejectedUntil > Date.now()) throw new Error("Duo userinfo rejected the token (HTTP 401)");
    if (rejectedUntil) rejected.delete(cacheKey);
  }
  if (!email && identityStore) {
    try {
      stored = await identityStore.get(storeKey);
    } catch (e) {
      console.warn(`duo-auth: identity store read failed (${e instanceof Error ? e.message : String(e)})`);
    }
    const age = stored?.email && typeof stored.at === "number" ? Date.now() - stored.at : Infinity;
    if (age < userinfoTiming.freshSeconds * 1000) {
      email = stored!.email;
      name ??= stored!.name;
      cacheUntil = stored!.at! + userinfoTiming.freshSeconds * 1000; // Duo is asked again 5 minutes after it last answered
    } else if (age > userinfoTiming.staleSeconds * 1000) {
      stored = null; // too old even as an outage fallback
    }
  }
  if (!email) {
    // Duo can't be asked: fall back to a recent stored identity for this same token (for the back-off only), else "try again".
    const unavailable = (message: string, retryAfterSecs: number): AuthInfo => {
      if (stored?.email) {
        console.warn(`duo-auth: ${message}; using the identity Duo gave for this token earlier`);
        const info: AuthInfo = { sub: String(claims.sub), email: stored.email, name: name ?? stored.name, scopes, exp: claims.exp };
        remember(tokenCache, cacheKey, { info, until: Math.min(info.exp * 1000, Date.now() + retryAfterSecs * 1000) });
        return info;
      }
      throw new IdentityUnavailableError(message, retryAfterSecs);
    };
    const backoff = lookupBackoff.get(cacheKey);
    if (backoff && backoff.until > Date.now()) return unavailable(backoff.message, Math.ceil((backoff.until - Date.now()) / 1000));
    if (backoff) lookupBackoff.delete(cacheKey);
    if (rateLimitedUntil > Date.now()) return unavailable("Duo userinfo is rate limiting", Math.ceil((rateLimitedUntil - Date.now()) / 1000));

    let u: { email?: string; name?: string };
    try {
      u = await userinfo(issuer, token);
    } catch (e) {
      if (e instanceof IdentityUnavailableError) {
        const secs = Math.min(userinfoTiming.maxBackoffSeconds, Math.max(userinfoTiming.minBackoffSeconds, Math.ceil(e.retryAfterSeconds ?? 0)));
        remember(lookupBackoff, cacheKey, { until: Date.now() + secs * 1000, message: e.message });
        if (e.rateLimited) rateLimitedUntil = Math.max(rateLimitedUntil, Date.now() + secs * 1000);
        return unavailable(e.message, secs);
      }
      remember(rejected, cacheKey, Date.now() + userinfoTiming.rejectedSeconds * 1000);
      throw e;
    }
    email = u.email;
    name ??= u.name;
    if (email && identityStore) {
      // KV needs a TTL of at least 60 s. The JWT is still verified on every request, and the entry dies with the token.
      const ttl = Math.max(60, Math.floor(Number(claims.exp) - Date.now() / 1000));
      try {
        await identityStore.put(storeKey, { email, ...(name ? { name } : {}), at: Date.now() }, ttl);
      } catch (e) {
        console.warn(`duo-auth: identity store write failed (${e instanceof Error ? e.message : String(e)})`);
      }
    }
  }

  const info: AuthInfo = { sub: String(claims.sub), email, name, scopes, exp: claims.exp };
  remember(tokenCache, cacheKey, { info, until: Math.min(info.exp * 1000, cacheUntil) });
  return info;
}

/** Tests: forget cached tokens and keys. */
export function resetDuoAuthCaches(): void {
  tokenCache.clear();
  lookupBackoff.clear();
  rejected.clear();
  rateLimitedUntil = 0;
  jwksCache.clear();
}
