// Screens every JSON-RPC message between the MCP client and the PC's dcc-mcp gateway.
//
// Requests are never forwarded as received: each allowed one is rebuilt from the fields this file recognises, so
// nothing the policy did not look at reaches the PC. Anything not recognised is refused (default deny).
//
//   client ──▶ screenMessage ──▶ forward | reply (error answered here) | drop
//   PC     ──▶ filterResult  ──▶ client   (tools/list and discovery results lose everything not allowlisted)

import {
  GATEWAY_ARGS,
  GATEWAY_TOOLS,
  LOADABLE_SKILLS,
  MAX_BATCH_CALLS,
  TOOLS,
  backendToolOfSlug,
  isAllowedBackendTool,
  type ToolSpec,
} from "./allowlist";
import { confinePath, validPrefix, type PathPolicy } from "./paths";

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type JsonObject = { [key: string]: Json };
export type RpcId = string | number | null;

export const ERR_INVALID_REQUEST = -32600;
export const ERR_METHOD_NOT_FOUND = -32601;
export const ERR_INVALID_PARAMS = -32602;
export const ERR_PARSE = -32700;

export type Decision =
  | { action: "forward"; message: JsonObject; method: string; tool?: string }
  | { action: "reply"; response: JsonObject }
  | { action: "drop" };

export function rpcError(id: RpcId, code: number, message: string): JsonObject {
  return { jsonrpc: "2.0", id, error: { code, message } };
}

const isObject = (v: unknown): v is JsonObject => typeof v === "object" && v !== null && !Array.isArray(v);
const isRpcId = (v: unknown): v is string | number => typeof v === "string" || (typeof v === "number" && Number.isFinite(v));
const clip = (s: string) => (s.length > 80 ? `${s.slice(0, 80)}...` : s).replace(/[^\x20-\x7e]/g, "?");

const NOTIFICATIONS = new Set(["notifications/initialized", "notifications/cancelled"]);

/** Fields the client may set on any gateway entry point that are dropped rather than forwarded. */
const DROPPED_ARGS = new Set(["response_format", "compact", "meta"]);

type Checked<T> = { ok: true; value: T } | { ok: false; reason: string };
const fail = (reason: string): { ok: false; reason: string } => ({ ok: false, reason });

export function screenMessage(raw: unknown, paths: PathPolicy): Decision {
  if (!isObject(raw)) return { action: "reply", response: rpcError(null, ERR_INVALID_REQUEST, "Invalid request") };
  const hasId = Object.prototype.hasOwnProperty.call(raw, "id");
  const method = raw.method;
  if (typeof method !== "string") {
    return hasId && (raw.result !== undefined || raw.error !== undefined)
      ? { action: "drop" }
      : { action: "reply", response: rpcError(null, ERR_INVALID_REQUEST, "Invalid request") };
  }

  if (!hasId) {
    if (!NOTIFICATIONS.has(method)) return { action: "drop" };
    const params: JsonObject = {};
    if (method === "notifications/cancelled" && isObject(raw.params)) {
      if (isRpcId(raw.params.requestId)) params.requestId = raw.params.requestId;
      if (typeof raw.params.reason === "string") params.reason = raw.params.reason.slice(0, 200);
    }
    return { action: "forward", method, message: { jsonrpc: "2.0", method, params } };
  }

  if (!isRpcId(raw.id)) return { action: "reply", response: rpcError(null, ERR_INVALID_REQUEST, "Invalid request id") };
  const id = raw.id;
  const params = raw.params === undefined || raw.params === null ? {} : raw.params;
  if (!isObject(params)) return { action: "reply", response: rpcError(id, ERR_INVALID_PARAMS, "params must be an object") };

  switch (method) {
    case "initialize": {
      const info = isObject(params.clientInfo) ? params.clientInfo : {};
      return {
        action: "forward",
        method,
        message: {
          jsonrpc: "2.0",
          id,
          method,
          params: {
            protocolVersion: typeof params.protocolVersion === "string" ? params.protocolVersion.slice(0, 32) : "2025-06-18",
            capabilities: {},
            clientInfo: {
              name: typeof info.name === "string" ? info.name.slice(0, 128) : "mcp-client",
              version: typeof info.version === "string" ? info.version.slice(0, 64) : "0",
            },
          },
        },
      };
    }
    case "ping":
      return { action: "forward", method, message: { jsonrpc: "2.0", id, method, params: {} } };
    case "tools/list": {
      const out: JsonObject = {};
      if (typeof params.cursor === "string" && params.cursor.length <= 512) out.cursor = params.cursor;
      return { action: "forward", method, message: { jsonrpc: "2.0", id, method, params: out } };
    }
    case "tools/call":
      return screenToolCall(id, params, paths);
    default:
      return { action: "reply", response: rpcError(id, ERR_METHOD_NOT_FOUND, `Method not supported: ${clip(method)}`) };
  }
}

function refuse(id: RpcId, message: string): Decision {
  return { action: "reply", response: rpcError(id, ERR_INVALID_PARAMS, message) };
}

function screenToolCall(id: RpcId, params: JsonObject, paths: PathPolicy): Decision {
  const name = params.name;
  if (typeof name !== "string") return refuse(id, "Tool name is required");
  const rawArgs = params.arguments === undefined || params.arguments === null ? {} : params.arguments;
  if (!isObject(rawArgs)) return refuse(id, "arguments must be an object");

  let checked: Checked<JsonObject>;
  if ((GATEWAY_TOOLS as readonly string[]).includes(name)) checked = screenGateway(name, rawArgs, paths);
  else if (isAllowedBackendTool(name)) checked = screenBackendArgs(TOOLS[name], rawArgs, paths);
  else return refuse(id, `Tool not permitted: ${clip(name)}`);

  if (!checked.ok) return refuse(id, `${clip(name)}: ${checked.reason}`);
  return {
    action: "forward",
    method: "tools/call",
    tool: name,
    message: { jsonrpc: "2.0", id, method: "tools/call", params: { name, arguments: checked.value } },
  };
}

function screenBackendArgs(spec: ToolSpec, args: JsonObject, paths: PathPolicy): Checked<JsonObject> {
  for (const key of Object.keys(args)) if (!spec.args.includes(key)) return fail(`argument not permitted: ${clip(key)}`);
  const out: JsonObject = {};
  for (const key of spec.args) if (Object.prototype.hasOwnProperty.call(args, key)) out[key] = args[key];

  for (const p of spec.paths) {
    if (p.name === "variants[].local_path") {
      const variants = args.variants;
      if (variants === undefined) continue;
      if (!Array.isArray(variants) || variants.length === 0 || variants.length > 16) return fail("variants must be a non-empty array");
      const cleaned: Json[] = [];
      for (const v of variants) {
        if (!isObject(v)) return fail("each variant must be an object");
        for (const k of Object.keys(v)) if (!spec.variantKeys?.includes(k)) return fail(`variant field not permitted: ${clip(k)}`);
        const res = confinePath(paths, v.local_path, p.kind, p.extensions);
        if (!res.ok) return fail(`local_path: ${res.reason}`);
        cleaned.push({ ...v, local_path: res.path });
      }
      out.variants = cleaned;
      continue;
    }
    if (args[p.name] === undefined) continue;
    const res = confinePath(paths, args[p.name], p.kind, p.extensions);
    if (!res.ok) return fail(`${p.name}: ${res.reason}`);
    out[p.name] = res.path;
  }
  for (const key of spec.uuids ?? []) {
    if (args[key] !== undefined && !(typeof args[key] === "string" && UUID.test(args[key] as string))) return fail(`${key} must be a job id`);
  }
  for (const key of spec.prefixes ?? []) {
    if (args[key] !== undefined && !validPrefix(args[key])) return fail(`${key} must be a plain file-name prefix`);
  }
  return { ok: true, value: out };
}

const UUID = /^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$/;

/** Only `meta.dcc.async` survives: it asks the PC to run the tool as a job that jobs_get_status can poll. */
function screenMeta(meta: unknown): Checked<JsonObject | undefined> {
  if (meta === undefined || meta === null) return { ok: true, value: undefined };
  if (!isObject(meta)) return fail("meta must be an object");
  const dcc = meta.dcc;
  if (dcc === undefined) return { ok: true, value: undefined };
  if (!isObject(dcc) || (dcc.async !== undefined && typeof dcc.async !== "boolean")) return fail("meta.dcc.async must be a boolean");
  return { ok: true, value: dcc.async === undefined ? undefined : { dcc: { async: dcc.async } } };
}

const stringList = (v: unknown, max: number): v is string[] =>
  Array.isArray(v) && v.length <= max && v.every((s) => typeof s === "string" && s.length <= 256);

function screenGateway(tool: string, args: JsonObject, paths: PathPolicy): Checked<JsonObject> {
  const allowed = GATEWAY_ARGS[tool];
  const out: JsonObject = {};
  for (const [key, value] of Object.entries(args)) {
    if (key === "meta" && tool === "call") {
      out.meta = value;
      continue;
    }
    if (DROPPED_ARGS.has(key)) continue;
    if (!allowed.includes(key)) return fail(`argument not permitted: ${clip(key)}`);
    out[key] = value;
  }

  switch (tool) {
    case "search": {
      if (out.kind !== undefined && !["tool", "skill", "all"].includes(String(out.kind))) return fail("kind must be tool, skill or all");
      if (out.limit !== undefined && !(Number.isInteger(out.limit) && (out.limit as number) >= 0 && (out.limit as number) <= 100)) return fail("limit must be 0-100");
      for (const k of ["query", "dcc_type", "dcc", "mode"]) if (out[k] !== undefined && (typeof out[k] !== "string" || (out[k] as string).length > 256)) return fail(`${k} must be a short string`);
      for (const k of ["tags", "tags_any"]) if (out[k] !== undefined && !stringList(out[k], 16)) return fail(`${k} must be a list of short strings`);
      return { ok: true, value: out };
    }
    case "describe": {
      if (out.tool_slug === undefined && out.skill_name === undefined) return fail("tool_slug or skill_name is required");
      if (out.tool_slug !== undefined) {
        const t = backendToolOfSlug(out.tool_slug);
        if (!t || !isAllowedBackendTool(t)) return fail("tool_slug is not permitted");
      }
      if (out.skill_name !== undefined && !(typeof out.skill_name === "string" && LOADABLE_SKILLS.has(out.skill_name))) return fail("skill is not permitted");
      return { ok: true, value: out };
    }
    case "load_skill": {
      const names: unknown[] = [];
      if (out.skill_name !== undefined) names.push(out.skill_name);
      if (out.skill_names !== undefined) {
        if (!Array.isArray(out.skill_names) || out.skill_names.length > 8) return fail("skill_names must be a short list");
        names.push(...out.skill_names);
      }
      if (names.length === 0) return fail("skill_name is required");
      if (!names.every((n) => typeof n === "string" && LOADABLE_SKILLS.has(n))) return fail("skill is not permitted");
      if (out.activate_groups !== undefined && typeof out.activate_groups !== "boolean") return fail("activate_groups must be a boolean");
      for (const k of ["dcc", "dcc_type"]) if (out[k] !== undefined && !(typeof out[k] === "string" && /^[A-Za-z0-9_-]{1,32}$/.test(out[k] as string))) return fail(`${k} must be a short name`);
      return { ok: true, value: out };
    }
    default:
      return screenCall(out, paths);
  }
}

function screenCall(out: JsonObject, paths: PathPolicy): Checked<JsonObject> {
  if (out.stop_on_error !== undefined && typeof out.stop_on_error !== "boolean") return fail("stop_on_error must be a boolean");
  const hasBatch = out.calls !== undefined;
  if (hasBatch === (out.tool_slug !== undefined)) return fail("give either tool_slug or calls");

  const screenOne = (entry: JsonObject): Checked<JsonObject> => {
    const t = backendToolOfSlug(entry.tool_slug);
    if (!t || !isAllowedBackendTool(t)) return fail("tool_slug is not permitted");
    if (entry.arguments !== undefined && entry.arguments !== null && !isObject(entry.arguments)) return fail("arguments must be an object");
    const args = screenBackendArgs(TOOLS[t], (entry.arguments ?? {}) as JsonObject, paths);
    if (!args.ok) return args;
    const meta = screenMeta(entry.meta);
    if (!meta.ok) return meta;
    const one: JsonObject = { tool_slug: entry.tool_slug as string, arguments: args.value };
    if (meta.value) one.meta = meta.value;
    return { ok: true, value: one };
  };

  let result: Checked<JsonObject>;
  if (!hasBatch) {
    result = screenOne(out);
  } else {
    const calls = out.calls;
    if (!Array.isArray(calls) || calls.length === 0 || calls.length > MAX_BATCH_CALLS) return fail(`calls must hold 1-${MAX_BATCH_CALLS} entries`);
    const cleaned: Json[] = [];
    for (const [i, entry] of calls.entries()) {
      if (!isObject(entry)) return fail(`calls[${i}] must be an object`);
      for (const k of Object.keys(entry)) if (!["tool_slug", "arguments", "meta"].includes(k)) return fail(`calls[${i}]: argument not permitted: ${clip(k)}`);
      const one = screenOne(entry);
      if (!one.ok) return fail(`calls[${i}]: ${one.reason}`);
      cleaned.push(one.value);
    }
    result = { ok: true, value: { calls: cleaned } };
    const topMeta = screenMeta(out.meta);
    if (!topMeta.ok) return topMeta;
    if (topMeta.value) result.value.meta = topMeta.value;
  }
  if (result.ok && out.stop_on_error !== undefined) result.value.stop_on_error = out.stop_on_error;
  return result;
}

// ---- results from the PC ----

const ALLOWED_LISTED = new Set<string>([...GATEWAY_TOOLS, ...Object.keys(TOOLS)]);

/** Capabilities and instructions the client sees; the PC's resources, prompts and logging are not offered. */
const INSTRUCTIONS =
  "ZBrush on a remote PC. Use search (kind=tool) to find a tool_slug, describe for its arguments, load_skill to load a skill by name, and call to run a tool. " +
  "Only the typed ZBrush tools are available (no Python execution) and every file or folder path must be inside the PC's allowed folder.";

function isListedElsewhereBlocked(item: unknown): boolean {
  if (!isObject(item)) return false;
  if (typeof item.tool_slug === "string") {
    const t = backendToolOfSlug(item.tool_slug);
    return !t || !isAllowedBackendTool(t);
  }
  const skill = typeof item.skill_name === "string" ? item.skill_name : typeof item.name === "string" ? item.name : undefined;
  return skill !== undefined && /^zbrush-/.test(skill) && !LOADABLE_SKILLS.has(skill);
}

function scrub(value: Json): Json {
  if (Array.isArray(value)) return value.filter((v) => !isListedElsewhereBlocked(v)).map(scrub);
  if (isObject(value)) {
    const out: JsonObject = {};
    for (const [k, v] of Object.entries(value)) out[k] = scrub(v);
    return out;
  }
  return value;
}

/** Applies the allowlist to a successful result from the PC for the given request method and tool. */
export function filterResult(method: string, tool: string | undefined, result: Json): Json {
  if (!isObject(result)) return result;
  if (method === "initialize") {
    const { capabilities: _c, instructions: _i, ...rest } = result;
    return { ...rest, capabilities: { tools: {} }, instructions: INSTRUCTIONS };
  }
  if (method === "tools/list") {
    const tools = Array.isArray(result.tools) ? result.tools.filter((t) => isObject(t) && typeof t.name === "string" && ALLOWED_LISTED.has(t.name)) : [];
    return { ...result, tools };
  }
  if (method === "tools/call" && (tool === "search" || tool === "describe" || tool === "load_skill") && Array.isArray(result.content)) {
    const content = result.content.map((c) => {
      if (!isObject(c) || c.type !== "text" || typeof c.text !== "string") return c;
      try {
        return { ...c, text: JSON.stringify(scrub(JSON.parse(c.text) as Json), null, 2) };
      } catch {
        return { ...c, text: "Result withheld: it could not be checked against the allowlist." };
      }
    });
    const { structuredContent: _s, ...rest } = result;
    return { ...rest, content };
  }
  return result;
}
