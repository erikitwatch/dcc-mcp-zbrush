// Shared test plumbing: a fake Worker environment, a Duo SSO stand-in (local RSA key, JWKS served by a mocked global
// fetch) and a fake dcc-mcp gateway that logs every request it receives.

import worker from "../src/index";
import type { Env } from "../src/index";
import { resetDuoAuthCaches, userinfoTiming } from "../src/duo-auth";

export const HOST = "mcp.wmtech.app";
export const ISSUER = "https://sso-test.sso.duosecurity.test/oidc/DIEXAMPLE0000";
export const MCP_PATH = "/mary/zbrush";
export const RESOURCE = `https://${HOST}${MCP_PATH}`;
export const UPSTREAM = "https://mary-zbrush.example.test";
export const CLAUDE_IP = "160.79.105.1";
export const BROWSER_IP = "8.8.8.8";
export const ERIK = "erik@thesolutiontailor.com";
export const OUTSIDER = "stranger@example.test";
export const ACCESS_ID = "access-client-id-value";
export const ACCESS_SECRET = "access-client-secret-value";
export const SECRET_VALUES = [ACCESS_ID, ACCESS_SECRET];
export const INSTANCE = "ab12cd34";
export const slug = (tool: string) => `zbrush.${INSTANCE}.${tool}`;

userinfoTiming.sleep = async () => {};

export function makeEnv(overrides: Partial<Record<keyof Env, unknown>> = {}): Env {
  const env: Record<string, unknown> = {
    DUO_SSO_ISSUER: ISSUER,
    ALLOWED_EMAILS: ERIK,
    ALLOWED_CIDRS: "160.79.104.0/21",
    MCP_PATH,
    UPSTREAM_ORIGIN: UPSTREAM,
    ALLOWED_PATH_ROOT: "C:\\ZBrushMCP\\",
    UPSTREAM_TIMEOUT_MS: "95000",
    CF_ACCESS_CLIENT_ID: ACCESS_ID,
    CF_ACCESS_CLIENT_SECRET: ACCESS_SECRET,
    ...overrides,
  };
  for (const k of Object.keys(env)) if (env[k] === undefined) delete env[k];
  return env as unknown as Env;
}

const ctx = { waitUntil() {}, passThroughOnException() {} } as unknown as ExecutionContext;
export const send = (env: Env, request: Request): Promise<Response> => (worker as any).fetch(request, env, ctx);

export const get = (env: Env, path: string, ip?: string, method = "GET") =>
  send(env, new Request(`https://${HOST}${path}`, { method, headers: ip ? { "CF-Connecting-IP": ip } : {} }));

// ---- b64url / Duo ----

const b64url = (b: ArrayBuffer | Uint8Array | string): string => {
  const bytes = typeof b === "string" ? new TextEncoder().encode(b) : new Uint8Array(b);
  let s = "";
  for (const x of bytes) s += String.fromCharCode(x);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
};

let keyPair: CryptoKeyPair;
let publicJwk: JsonWebKey;
const KID = "test-key-1";
let tokenSeq = 0;

export async function signToken(o: { email?: string | null; aud?: string; iss?: string; expInSeconds?: number } = {}): Promise<string> {
  const now = Math.floor(Date.now() / 1000);
  const email = o.email === undefined ? ERIK : o.email;
  const payload: Record<string, unknown> = {
    iss: o.iss ?? ISSUER,
    sub: `user-${email ?? "none"}`,
    aud: o.aud ?? RESOURCE,
    scope: "openid email profile offline_access",
    iat: now,
    exp: now + (o.expInSeconds ?? 3600),
    jti: `t${++tokenSeq}`,
    ...(email ? { email } : {}),
  };
  const input = `${b64url(JSON.stringify({ alg: "RS256", typ: "JWT", kid: KID }))}.${b64url(JSON.stringify(payload))}`;
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", keyPair.privateKey, new TextEncoder().encode(input));
  return `${input}.${b64url(sig)}`;
}

// ---- fake gateway ----

export interface UpstreamCall {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: any;
}

export const upstream = {
  calls: [] as UpstreamCall[],
  /** Builds the reply for one JSON-RPC request the gateway received. */
  reply: (req: any): any => defaultReply(req),
  behaviour: "ok" as "ok" | "hang" | "down" | "redirect" | "html" | "stall-body",
  /** Replaces the whole HTTP reply for a request body when it returns a Response. */
  raw: undefined as undefined | ((body: any) => Response | undefined),
  reset() {
    this.raw = undefined;
    this.calls = [];
    this.reply = (req) => defaultReply(req);
    this.behaviour = "ok";
  },
};

const GATEWAY_TOOL_LIST = ["search", "describe", "load_skill", "call", "execute_python", "lease", "zbrush_scripting__execute_python", "zbrush_scene__get_scene_info"].map((name) => ({
  name,
  description: name,
  inputSchema: { type: "object" },
}));

function defaultReply(req: any): any {
  if (req.method === "initialize") {
    return {
      jsonrpc: "2.0",
      id: req.id,
      result: { protocolVersion: "2025-06-18", serverInfo: { name: "dcc-mcp-gateway", version: "1" }, capabilities: { tools: {}, resources: { subscribe: true }, prompts: {}, logging: {} }, instructions: "read gateway://docs" },
    };
  }
  if (req.method === "tools/list") return { jsonrpc: "2.0", id: req.id, result: { tools: GATEWAY_TOOL_LIST } };
  return { jsonrpc: "2.0", id: req.id, result: { content: [{ type: "text", text: "{\"ok\":true}" }], isError: false } };
}

const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", ...headers } });

export async function installFakes(): Promise<void> {
  keyPair = (await crypto.subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"])) as CryptoKeyPair;
  publicJwk = Object.assign({}, (await crypto.subtle.exportKey("jwk", keyPair.publicKey)) as JsonWebKey, { kid: KID, alg: "RS256", use: "sig" });

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url);
    if (url.href === `${ISSUER}/jwks`) return json({ keys: [publicJwk] });
    if (url.href === `${ISSUER}/userinfo`) return json({ sub: "user-none" });
    if (url.origin === UPSTREAM) {
      const headers: Record<string, string> = {};
      new Headers(init?.headers).forEach((v, k) => (headers[k] = v));
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      upstream.calls.push({ url: url.href, method: (init?.method ?? "GET").toUpperCase(), headers, body });
      if (upstream.behaviour === "hang") {
        return new Promise<Response>((_, reject) => {
          const keepAlive = setInterval(() => {}, 50);
          init?.signal?.addEventListener("abort", () => {
            clearInterval(keepAlive);
            reject(init.signal!.reason);
          });
        });
      }
      if (upstream.behaviour === "down") throw new TypeError("fetch failed (simulated)");
      if (upstream.behaviour === "redirect") return new Response(null, { status: 302, headers: { Location: "https://login.example.test/" } });
      if (upstream.behaviour === "html") return new Response("<html>nope</html>", { status: 200, headers: { "Content-Type": "text/html" } });
      if (upstream.behaviour === "stall-body") {
        const keepAlive = setInterval(() => {}, 50);
        const stream = new ReadableStream({
          start(controller) {
            init?.signal?.addEventListener("abort", () => {
              clearInterval(keepAlive);
              controller.error(init.signal!.reason);
            });
          },
        });
        return new Response(stream, { status: 200, headers: { "Content-Type": "application/json" } });
      }
      const custom = upstream.raw?.(body);
      if (custom) return custom;
      const items = Array.isArray(body) ? body : [body];
      const replies = items.filter((m) => m.id !== undefined).map((m) => upstream.reply(m));
      if (replies.length === 0) return new Response(null, { status: 202 });
      return json(Array.isArray(body) ? replies : replies[0], 200, { "Mcp-Session-Id": "gw-session-1" });
    }
    return new Response(`unexpected fetch in test: ${url}`, { status: 599 });
  }) as typeof fetch;
}

export function resetAll(): void {
  resetDuoAuthCaches();
  upstream.reset();
}

export async function mcpPost(env: Env, token: string | null, body: unknown, o: { ip?: string; path?: string; headers?: Record<string, string> } = {}): Promise<Response> {
  const headers: Record<string, string> = { "Content-Type": "application/json", "CF-Connecting-IP": o.ip ?? CLAUDE_IP, ...o.headers };
  if (token) headers.Authorization = `Bearer ${token}`;
  return send(env, new Request(`https://${HOST}${o.path ?? MCP_PATH}`, { method: "POST", headers, body: typeof body === "string" ? body : JSON.stringify(body) }));
}

let rpcId = 0;
export const call = (name: string, args: unknown = {}) => ({ jsonrpc: "2.0", id: ++rpcId, method: "tools/call", params: { name, arguments: args } });

export async function rpc(env: Env, body: unknown, token?: string): Promise<any> {
  const res = await mcpPost(env, token ?? (await signToken()), body);
  return res.status === 202 ? null : res.json();
}

/** Silences console.warn/log/error while fn runs (expected refusals log a line). */
export async function quiet<T>(fn: () => Promise<T>): Promise<T> {
  const saved = [console.warn, console.log, console.error];
  console.warn = console.log = console.error = () => {};
  try {
    return await fn();
  } finally {
    [console.warn, console.log, console.error] = saved;
  }
}
