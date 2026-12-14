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
  MAX_REPLY_BYTES?: string;
  CF_ACCESS_CLIENT_ID?: string;
  CF_ACCESS_CLIENT_SECRET?: string;
}

export const ERR_UPSTREAM = -32000;
export const ERR_UPSTREAM_TIMEOUT = -32001;

const DEFAULT_TIMEOUT_MS = 95_000;
/** Cloudflare cuts a proxied response at about 100 s, so a longer wait could never be answered. */
const MAX_TIMEOUT_MS = 99_000;
const DEFAULT_MAX_BODY = 262_144;
const DEFAULT_MAX_REPLY = 4_194_304;
const SESSION_ID = /^[\x21-\x7e]{1,128}$/;

function boundedInt(raw: string | undefined, fallback: number, min: number, max: number): number {
  const n = Number((raw ?? "").trim());
  if (!Number.isInteger(n) || n < min) return fallback;
  return Math.min(n, max);
}

export const timeoutMs = (env: ProxyEnv) => boundedInt(env.UPSTREAM_TIMEOUT_MS, DEFAULT_TIMEOUT_MS, 1_000, MAX_TIMEOUT_MS);
export const maxBodyBytes = (env: ProxyEnv) => boundedInt(env.MAX_BODY_BYTES, DEFAULT_MAX_BODY, 1_024, 4_194_304);
export const maxReplyBytes = (env: ProxyEnv) => boundedInt(env.MAX_REPLY_BYTES, DEFAULT_MAX_REPLY, 1_024, 33_554_432);

export function upstreamUrl(env: ProxyEnv): string | undefined {
  try {
    const u = new URL((env.UPSTREAM_ORIGIN ?? "").trim());
    if (u.protocol !== "https:" || u.username || u.password || (u.pathname !== "/" && u.pathname !== "") || u.search || u.hash) return undefined;
    return `${u.origin}/mcp`;
  } catch {
    return undefined;
  }
}

const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", ...headers } });

const TIMEOUT_MESSAGE =
  "The PC did not answer in time. The operation may still be running in ZBrush: do not retry it blindly. " +
  "Check the scene with get_scene_info, or start long operations with meta.dcc.async=true and poll jobs_get_status.";
const UNREACHABLE_MESSAGE = "The ZBrush PC could not be reached.";
const BAD_REPLY_MESSAGE = "The ZBrush PC sent a reply that could not be used.";
const PC_ERROR_MESSAGE = "The ZBrush PC reported an error.";

async function readLimited(body: ReadableStream<Uint8Array> | null, declared: string | null, max: number): Promise<string | "too-large"> {
  const length = Number(declared ?? "0");
  if (Number.isFinite(length) && length > max) return "too-large";
  if (!body) return "";
  const reader = body.getReader();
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

/** True when two messages of a batch carry the same id (an id of 1 and of "1" are different). */
function hasDuplicateIds(items: unknown[]): boolean {
  const seen = new Set<string>();
  for (const item of items) {
    if (typeof item !== "object" || item === null || Array.isArray(item)) continue;
    const id = (item as JsonObject).id;
    if (typeof id !== "string" && typeof id !== "number") continue;
    const key = JSON.stringify(id);
    if (seen.has(key)) return true;
    seen.add(key);
  }
  return false;
}

const isTimeout = (e: unknown) => e instanceof Error && (e.name === "TimeoutError" || e.name === "AbortError");

/** Handles one POST to the MCP endpoint for a signed-in, allow-listed user. */
export async function handleMcpPost(request: Request, env: ProxyEnv): Promise<Response> {
  const url = upstreamUrl(env);
  if (!url || !env.CF_ACCESS_CLIENT_ID || !env.CF_ACCESS_CLIENT_SECRET) {
    console.error("upstream is not configured");
    return json(rpcError(null, ERR_UPSTREAM, "The ZBrush PC is not connected to this server yet."), 503);
  }

  const text = await readLimited(request.body, request.headers.get("Content-Length"), maxBodyBytes(env));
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
  if (isBatch && hasDuplicateIds(items)) return json(rpcError(null, ERR_INVALID_REQUEST, "Request ids in a batch must be unique"), 400);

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
    return json(isBatch ? all : (all[0] ?? rpcError(null, code, message)), status);
  };
  const timedOut = () => upstreamError(ERR_UPSTREAM_TIMEOUT, TIMEOUT_MESSAGE, 200);

  let res: Response;
  let replyText: string | "too-large";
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
    if (res.status === 202 && local.length === 0) {
      await res.body?.cancel();
      return new Response(null, { status: 202 });
    }
    if (res.status === 524 || res.status === 504) {
      await res.body?.cancel();
      return timedOut();
    }
    const contentType = res.headers.get("Content-Type") ?? "";
    if ((res.status >= 300 && res.status !== 400) || !contentType.includes("application/json")) {
      console.warn(`upstream answered ${res.status}`);
      await res.body?.cancel();
      return upstreamError(ERR_UPSTREAM, UNREACHABLE_MESSAGE, 502);
    }
    replyText = await readLimited(res.body, res.headers.get("Content-Length"), maxReplyBytes(env));
  } catch (e) {
    console.warn(isTimeout(e) ? "upstream timed out" : "upstream request failed");
    return isTimeout(e) ? timedOut() : upstreamError(ERR_UPSTREAM, UNREACHABLE_MESSAGE, 502);
  }
  if (replyText === "too-large") {
    console.warn("upstream reply over the size cap");
    return upstreamError(ERR_UPSTREAM, BAD_REPLY_MESSAGE, 502);
  }

  let reply: Json;
  try {
    reply = JSON.parse(replyText) as Json;
  } catch {
    return upstreamError(ERR_UPSTREAM, BAD_REPLY_MESSAGE, 502);
  }

  const answered = new Set<string>();
  const replies: Json[] = [];
  for (const r of Array.isArray(reply) ? reply : [reply]) {
    if (typeof r !== "object" || r === null || Array.isArray(r) || r.id === undefined) continue;
    const key = JSON.stringify(r.id);
    const p = pending.get(key);
    if (!p || answered.has(key)) continue;
    answered.add(key);
    if (r.result !== undefined && r.result !== null) {
      replies.push({ jsonrpc: "2.0", id: p.id, result: filterResult(p.method, p.tool, r.result) });
    } else if (typeof r.error === "object" && r.error !== null && !Array.isArray(r.error)) {
      const code = r.error.code;
      replies.push(rpcError(p.id, typeof code === "number" && Number.isInteger(code) ? code : ERR_UPSTREAM, PC_ERROR_MESSAGE));
    } else {
      replies.push(rpcError(p.id, ERR_UPSTREAM, BAD_REPLY_MESSAGE));
    }
  }
  for (const [key, p] of pending) {
    if (!answered.has(key)) replies.push(rpcError(p.id, ERR_UPSTREAM, BAD_REPLY_MESSAGE));
  }

  const out: Json = isBatch ? [...local, ...replies] : (replies[0] ?? rpcError(null, ERR_UPSTREAM, BAD_REPLY_MESSAGE));
  const headers: Record<string, string> = {};
  const sid = res.headers.get("Mcp-Session-Id");
  if (sid && SESSION_ID.test(sid)) headers["Mcp-Session-Id"] = sid;
  return json(out, 200, headers);
}
