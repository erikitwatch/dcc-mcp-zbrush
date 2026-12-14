// Remote MCP server for one person's ZBrush, reached through a Cloudflare Tunnel.
//
//   MCP client ──OAuth (Duo Single Sign-On is the authorization server)──▶ this Worker
//                                                                          ├─ allowlist + path confinement (policy.ts, paths.ts)
//                                                                          └──▶ https://<tunnel>/mcp  (Cloudflare Access service token)
//                                                                               the dcc-mcp gateway on the PC, 127.0.0.1:9765
//
// Same shell as the other wmtech.app MCP Workers (ninja-mcp, unifi-mcp): source-IP allow-list, RFC 9728
// protected-resource metadata pointing at Duo SSO, bearer-token check, email allow-list (fail closed). Instead of
// registering tools here, every JSON-RPC message is screened and then proxied (proxy.ts).

import { IdentityUnavailableError, authenticate, type AuthInfo, type DuoSsoEnv } from "./duo-auth";
import { ipAllowSummary, ipGate, type IpAllowEnv } from "./ip-allow";
import { GATEWAY_TOOLS, LOADABLE_SKILLS, TOOLS } from "./allowlist";
import { pathPolicy } from "./paths";
import { handleMcpPost, maxBodyBytes, timeoutMs, upstreamConfigured, type ProxyEnv } from "./proxy";

export interface Env extends DuoSsoEnv, IpAllowEnv, ProxyEnv {
  /** Comma-separated emails allowed to use the server. Empty = nobody (fail closed). */
  ALLOWED_EMAILS?: string;
  /** Path of the MCP endpoint (default "/mcp"). */
  MCP_PATH?: string;
}

const NAME = "ZBrush";
const DESCRIPTION = "ZBrush (remote PC)";

/** Normalised MCP endpoint path: leading slash, no trailing slash. */
export function mcpPathOf(env: { MCP_PATH?: string }): string {
  const p = (env.MCP_PATH ?? "").trim().replace(/\/+$/, "");
  if (!p) return "/mcp";
  return p.startsWith("/") ? p : `/${p}`;
}

const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", ...headers } });

function cors(res: Response, req: Request): Response {
  const origin = req.headers.get("Origin");
  if (!origin) return res;
  const r = new Response(res.body, res);
  r.headers.set("Access-Control-Allow-Origin", origin);
  r.headers.set("Access-Control-Allow-Methods", "POST, OPTIONS");
  r.headers.set("Access-Control-Allow-Headers", "Authorization, Content-Type, Mcp-Session-Id, Mcp-Protocol-Version");
  r.headers.set("Access-Control-Expose-Headers", "WWW-Authenticate, Mcp-Session-Id");
  return r;
}

// offline_access makes Duo issue a refresh token; without it the connector re-prompts every hour.
const SCOPES_SUPPORTED = ["openid", "email", "profile", "offline_access"];

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const mcpPath = mcpPathOf(env);
    const healthPath = `${mcpPath}/health`;
    const prmPath = `/.well-known/oauth-protected-resource${mcpPath}`;

    // Source-IP allow-list first: anything that isn't claude.ai never reaches auth or the PC.
    const refused = ipGate(request, env, (p) => p.startsWith("/.well-known/") || ((p === mcpPath || p.startsWith(`${mcpPath}/`)) && p !== healthPath));
    if (refused) return refused;

    const url = new URL(request.url);
    const issuer = env.DUO_SSO_ISSUER?.replace(/\/$/, "");
    const resource = `${url.origin}${mcpPath}`;
    const prm = `${url.origin}${prmPath}`;

    if (request.method === "OPTIONS") return cors(new Response(null, { status: 204 }), request);

    if (url.pathname === "/.well-known/oauth-protected-resource" || url.pathname === prmPath) {
      return cors(
        json({
          resource,
          authorization_servers: issuer ? [issuer] : [],
          scopes_supported: SCOPES_SUPPORTED,
          bearer_methods_supported: ["header"],
          resource_name: DESCRIPTION,
        }),
        request,
      );
    }

    if (url.pathname === "/" || url.pathname === "/health" || url.pathname === healthPath) {
      const policy = pathPolicy(env.ALLOWED_PATH_ROOT);
      return json({
        ok: true,
        service: NAME,
        mcp: resource,
        issuerConfigured: !!issuer,
        introspectionConfigured: !!(env.DUO_SSO_CLIENT_ID && env.DUO_SSO_CLIENT_SECRET),
        ip_allowlist: ipAllowSummary(request, env),
        upstream_configured: upstreamConfigured(env),
        path_root: policy.root ? policy.rootText : null,
        upstream_timeout_ms: timeoutMs(env),
        max_body_bytes: maxBodyBytes(env),
        allow_list: (env.ALLOWED_EMAILS ?? "").split(",").filter((s) => s.trim()).length,
        tools: Object.keys(TOOLS).length,
        gateway_tools: GATEWAY_TOOLS.length,
        loadable_skills: LOADABLE_SKILLS.size,
      });
    }

    if (url.pathname !== mcpPath) return new Response("Not Found", { status: 404 });
    if (!issuer) return json({ error: "server_error", error_description: "DUO_SSO_ISSUER is not configured" }, 500);

    const unauthorized = (desc: string) =>
      cors(
        json({ error: "invalid_token", error_description: desc }, 401, {
          "WWW-Authenticate": `Bearer realm="${NAME}", resource_metadata="${prm}", error="invalid_token", error_description="${desc.replace(/[^\x20-\x7e]/g, "?").replace(/"/g, "'")}"`,
        }),
        request,
      );

    const auth = request.headers.get("Authorization") ?? "";
    if (!auth.startsWith("Bearer ")) return unauthorized("Missing bearer token");
    let who: AuthInfo;
    try {
      who = await authenticate(auth.slice(7).trim(), env, resource);
    } catch (e) {
      if (e instanceof IdentityUnavailableError) {
        console.warn("identity lookup failed");
        return cors(
          json({ error: "temporarily_unavailable", error_description: "Couldn't confirm your Duo sign-in just now. Try again in a few seconds." }, 503, {
            "Retry-After": String(Math.max(5, Math.ceil(e.retryAfterSeconds ?? 0))),
          }),
          request,
        );
      }
      return unauthorized(e instanceof Error ? e.message : "Invalid token");
    }

    const allow = new Set((env.ALLOWED_EMAILS ?? "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean));
    // Fail closed: an empty or missing ALLOWED_EMAILS lets nobody in.
    if (!allow.has(who.email?.toLowerCase() ?? "")) {
      return cors(json({ error: "access_denied", error_description: "Signed in via Duo but not on this server's allow list." }, 403), request);
    }

    // The gateway's SSE stream and session teardown are not offered: every request is a plain JSON POST.
    if (request.method !== "POST") return cors(new Response("Method Not Allowed", { status: 405, headers: { Allow: "POST" } }), request);
    return cors(await handleMcpPost(request, env), request);
  },
} satisfies ExportedHandler<Env>;
