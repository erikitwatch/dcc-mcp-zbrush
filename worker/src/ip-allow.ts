// Source-IP allow-list for MCP Workers.
//
// claude.ai reaches remote MCP servers from Anthropic's published outbound range
// (https://platform.claude.com/docs/en/api/ip-addresses). Nothing else ever needs to call /mcp or
// the OAuth discovery documents on these Workers, so by default everything except the health page
// is refused unless the request comes from that range.
//
//   ALLOWED_CIDRS  (var, optional)  comma/space-separated IPv4 CIDRs or single addresses.
//                                   Unset → Anthropic's range only.  "*" → allow-list disabled.
//                                   Add your own IP (e.g. "160.79.104.0/21, 203.0.113.7") to test
//                                   from Claude Code, MCP Inspector or curl.
//
// IPv6 clients are refused unless the list is "*" (claude.ai connectors are IPv4-only).

export const ANTHROPIC_EGRESS_IPV4 = "160.79.104.0/21";

export interface IpAllowEnv {
  ALLOWED_CIDRS?: string;
}

type Cidr = { base: number; mask: number; text: string };

const cache = new Map<string, Cidr[] | "any">();

function ipv4ToInt(ip: string): number | undefined {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(ip.trim());
  if (!m) return undefined;
  let n = 0;
  for (let i = 1; i <= 4; i++) {
    const o = Number(m[i]);
    if (o > 255) return undefined;
    n = (n << 8) | o;
  }
  return n >>> 0;
}

function parseList(raw: string | undefined): Cidr[] | "any" {
  const key = (raw ?? "").trim() || ANTHROPIC_EGRESS_IPV4;
  const hit = cache.get(key);
  if (hit) return hit;
  if (key === "*") {
    cache.set(key, "any");
    return "any";
  }
  const out: Cidr[] = [];
  for (const part of key.split(/[\s,]+/).filter(Boolean)) {
    const [ip, bitsStr] = part.split("/");
    const base = ipv4ToInt(ip);
    const bits = bitsStr === undefined ? 32 : Number(bitsStr);
    if (base === undefined || !Number.isInteger(bits) || bits < 0 || bits > 32) {
      console.warn(`ALLOWED_CIDRS: ignoring invalid entry "${part}"`);
      continue;
    }
    const mask = bits === 0 ? 0 : (0xffffffff << (32 - bits)) >>> 0;
    out.push({ base: (base & mask) >>> 0, mask, text: part });
  }
  // An unparsable list must fail closed, not open: fall back to Anthropic's range.
  const result = out.length ? out : parseList(ANTHROPIC_EGRESS_IPV4);
  cache.set(key, result);
  return result;
}

export function clientIp(request: Request): string {
  return request.headers.get("CF-Connecting-IP") ?? request.headers.get("X-Real-IP") ?? "";
}

export function ipAllowed(request: Request, env: IpAllowEnv): { allowed: boolean; ip: string; list: string } {
  const list = parseList(env.ALLOWED_CIDRS);
  const ip = clientIp(request);
  if (list === "any") return { allowed: true, ip, list: "*" };
  const n = ipv4ToInt(ip);
  const allowed = n !== undefined && list.some((c) => ((n & c.mask) >>> 0) === c.base);
  return { allowed, ip, list: list.map((c) => c.text).join(", ") };
}

/** Paths that are only ever called by the MCP client's backend (never by a person's browser). */
export function isMachinePath(pathname: string): boolean {
  return pathname === "/mcp" || pathname.startsWith("/mcp/") || pathname.startsWith("/.well-known/");
}

/**
 * Returns a 403 Response when `request` targets a machine path from a disallowed IP, otherwise undefined.
 * Call it first thing in fetch(); the health page and any browser-facing OAuth routes stay reachable.
 */
export function ipGate(request: Request, env: IpAllowEnv, gated: (pathname: string) => boolean = isMachinePath): Response | undefined {
  const { pathname } = new URL(request.url);
  if (!gated(pathname)) return undefined;
  const v = ipAllowed(request, env);
  if (v.allowed) return undefined;
  console.warn(`ip-allow: refused ${request.method} ${pathname} from ${v.ip || "unknown"} (allowed: ${v.list})`);
  return new Response(
    JSON.stringify({ error: "forbidden", error_description: "This MCP server only accepts connections from claude.ai's published IP range." }),
    { status: 403, headers: { "Content-Type": "application/json" } },
  );
}

/** Summary for the /health page. */
export function ipAllowSummary(request: Request, env: IpAllowEnv) {
  const v = ipAllowed(request, env);
  return { allowed_cidrs: v.list, your_ip: v.ip || null, you_would_be_allowed: v.allowed };
}
