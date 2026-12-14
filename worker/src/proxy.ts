// Sends screened messages to the dcc-mcp gateway behind the Cloudflare Tunnel and screens what comes back.
//
// The upstream URL is always `${UPSTREAM_ORIGIN}/mcp`: the gateway also serves admin, REST and per-instance proxy
// routes through the same tunnel, and none of them are reachable from here. Only the Access service-token headers,
// the content headers and Mcp-Session-Id are sent; the caller's Authorization header never leaves the Worker.

import { ERR_INVALID_REQUEST, ERR_PARSE, filterResult, rpcError, screenMessage, type Decision, type Json, type JsonObject, type RpcId } from "./policy";
import { pathPolicy } from "./paths";

export interface ProxyEnv {
  UPSTREAM_ORIGIN?: string;
  ALLOWED_PATH_ROOT?: string;
  UPSTREAM_TIMEOUT_MS?: string;
  MAX_BODY_BYTES?: string;
  CF_ACCESS_CLIENT_ID?: string;
  CF_ACCESS_CLIENT_SECRET?: string;
}

export const ERR_UPSTREAM = -32000;
export const ERR_UPSTREAM_TIMEOUT = -32001;

const DEFAULT_TIMEOUT_MS = 95_000;
const DEFAULT_MAX_BODY = 262_144;
const SESSION_ID = /^[\x21-\x7e]{1,128}$/;

function boundedInt(raw: string | undefined, fallback: number, min: number, max: number): number {
  const n = Number((raw ?? "").trim());
  return Number.isInteger(n) && n >= min && n <= max ? n : fallback;
}

export const timeoutMs = (env: ProxyEnv) => boundedInt(env.UPSTREAM_TIMEOUT_MS, DEFAULT_TIMEOUT_MS, 1_000, 300_000);
export const maxBodyBytes = (env: ProxyEnv) => boundedInt(env.MAX_BODY_BYTES, DEFAULT_MAX_BODY, 1_024, 4_194_304);

export function upstreamUrl(env: ProxyEnv): string | undefined {
  try {
    const u = new URL((env.UPSTREAM_ORIGIN ?? "").trim());
    if (u.protocol !== "https:" || u.username || u.password || (u.pathname !== "/" && u.pathname !== "") || u.search || u.hash) return undefined;
    return `${u.origin}/mcp`;
  } catch {
    return undefined;
  }
}

export const upstreamConfigured = (env: ProxyEnv) => !!upstreamUrl(env) && !!env.CF_ACCESS_CLIENT_ID && !!env.CF_ACCESS_CLIENT_SECRET;

const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", ...headers } });

const TIMEOUT_MESSAGE =
  "The PC did not answer in time. The operation may still be running in ZBrush: do not retry it blindly. " +
  "Check the scene with get_scene_info, or start long operations with meta.dcc.async=true and poll jobs_get_status.";

async function readLimited(request: Request, max: number): Promise<string | "too-large"> {
  const declared = Number(request.headers.get("Content-Length") ?? "0");
  if (Number.isFinite(declared) && declared > max) return "too-large";
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > max) {
      await reader.cancel();
      return "too-large";
    }
    chunks.push(value);
  }
  const all = new Uint8Array(total);
  let at = 0;
  for (const c of chunks) {
    all.set(c, at);
    at += c.byteLength;
  }
  return new TextDecoder().decode(all);
}

interface Pending {
  id: RpcId;
  method: string;
  tool?: string;
}

const idOf = (m: JsonObject): RpcId => (typeof m.id === "string" || typeof m.id === "number" ? m.id : null);

function sessionHeaders(request: Request): Record<string, string> {
  const sid = request.headers.get("Mcp-Session-Id");
  return sid && SESSION_ID.test(sid) ? { "Mcp-Session-Id": sid } : {};
}

/** Handles one POST to the MCP endpoint for a signed-in, allow-listed user. */
export async function handleMcpPost(request: Request, env: ProxyEnv): Promise<Response> {
  const url = upstreamUrl(env);
  if (!url || !env.CF_ACCESS_CLIENT_ID || !env.CF_ACCESS_CLIENT_SECRET) {
    console.error("upstream is not configured");
    return json(rpcError(null, ERR_UPSTREAM, "The ZBrush PC is not connected to this server yet."), 503);
  }

  const text = await readLimited(request, maxBodyBytes(env));
  if (text === "too-large") return json(rpcError(null, ERR_INVALID_REQUEST, "Request body is too large"), 413);
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    return json(rpcError(null, ERR_PARSE, "Parse error"), 400);
  }

  const isBatch = Array.isArray(body);
  const items: unknown[] = isBatch ? (body as unknown[]) : [body];
  if (items.length === 0 || items.length > 50) return json(rpcError(null, ERR_INVALID_REQUEST, "Invalid request"), 400);

  const paths = pathPolicy(env.ALLOWED_PATH_ROOT);
  const local: JsonObject[] = [];
  const forwarded: JsonObject[] = [];
  const pending = new Map<string, Pending>();
  for (const item of items) {
    const d: Decision = screenMessage(item, paths);
    if (d.action === "reply") local.push(d.response);
    else if (d.action === "forward") {
      forwarded.push(d.message);
      if (d.message.id !== undefined) pending.set(JSON.stringify(d.message.id), { id: idOf(d.message), method: d.method, tool: d.tool });
    }
  }

  if (forwarded.length === 0) {
    if (local.length === 0) return new Response(null, { status: 202 });
    return json(isBatch ? local : local[0]);
  }

  const upstreamError = (code: number, message: string, status: number): Response => {
    const errors = [...pending.values()].map((p) => rpcError(p.id, code, message));
    const all = [...local, ...errors];
    return json(isBatch ? all : all[0] ?? rpcError(null, code, message), status);
  };

  let res: Response;
  try {
    res = await fetch(url, {
      method: "POST",
      redirect: "manual",
      signal: AbortSignal.timeout(timeoutMs(env)),
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "CF-Access-Client-Id": env.CF_ACCESS_CLIENT_ID,
        "CF-Access-Client-Secret": env.CF_ACCESS_CLIENT_SECRET,
        ...sessionHeaders(request),
      },
      body: JSON.stringify(isBatch ? forwarded : forwarded[0]),
    });
  } catch (e) {
    const timedOut = e instanceof Error && (e.name === "TimeoutError" || e.name === "AbortError");
    console.warn(timedOut ? "upstream timed out" : "upstream request failed");
    return timedOut ? upstreamError(ERR_UPSTREAM_TIMEOUT, TIMEOUT_MESSAGE, 200) : upstreamError(ERR_UPSTREAM, "The ZBrush PC could not be reached.", 502);
  }

  if (res.status === 202 && local.length === 0) return new Response(null, { status: 202 });
  if (res.status === 524 || res.status === 504) return upstreamError(ERR_UPSTREAM_TIMEOUT, TIMEOUT_MESSAGE, 200);
  const contentType = res.headers.get("Content-Type") ?? "";
  if ((res.status >= 300 && res.status !== 400) || !contentType.includes("application/json")) {
    console.warn(`upstream answered ${res.status}`);
    await res.body?.cancel();
    return upstreamError(ERR_UPSTREAM, "The ZBrush PC could not be reached.", 502);
  }

  let reply: Json;
  try {
    reply = (await res.json()) as Json;
  } catch {
    return upstreamError(ERR_UPSTREAM, "The ZBrush PC sent a reply that could not be read.", 502);
  }

  const screen = (r: Json): Json => {
    if (typeof r !== "object" || r === null || Array.isArray(r)) return rpcError(null, ERR_UPSTREAM, "Unexpected reply from the ZBrush PC.");
    const p = r.id !== undefined ? pending.get(JSON.stringify(r.id)) : undefined;
    if (!p || r.result === undefined) return p ? { jsonrpc: "2.0", id: r.id as RpcId, ...(r.error ? { error: r.error } : {}) } : rpcError(null, ERR_UPSTREAM, "Unexpected reply from the ZBrush PC.");
    return { jsonrpc: "2.0", id: r.id as RpcId, result: filterResult(p.method, p.tool, r.result) };
  };

  const replies = (Array.isArray(reply) ? reply : [reply]).map(screen);
  const out: Json = isBatch ? [...local, ...replies] : replies[0];
  const headers: Record<string, string> = {};
  const sid = res.headers.get("Mcp-Session-Id");
  if (sid && SESSION_ID.test(sid)) headers["Mcp-Session-Id"] = sid;
  return json(out, 200, headers);
}
