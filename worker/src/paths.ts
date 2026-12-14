// Confines every file or directory argument to one folder on the PC (ALLOWED_PATH_ROOT).
//
// The Worker cannot see the PC's disk, so the check is lexical and deliberately strict: only absolute drive paths
// (C:\...) made of plain ASCII segments are accepted. Forward slashes are turned into backslashes, "." and ".."
// are resolved, and the result is compared with the root segment by segment, ignoring case. UNC and device prefixes
// (\\server\share, \\?\C:\, \\.\, \??\), rooted-without-drive paths, drive-relative paths (C:foo), alternate data
// streams, 8.3 short names (~), reserved device names, wildcards, control characters and non-ASCII are refused
// rather than interpreted. What is forwarded is the normalized form, never the original text.
// Junctions or symlinks that already exist inside the root are outside what a lexical check can see.

import type { PathKind } from "./allowlist";

export const DEFAULT_PATH_ROOT = "C:\\ZBrushMCP\\";

const MAX_PATH_LENGTH = 260;
const RESERVED = /^(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])$/i;
const FORBIDDEN_CHARS = /[\u0000-\u001f"*<>?|~\u007f-\uffff]/;

export type PathResult = { ok: true; path: string } | { ok: false; reason: string };

interface Parsed {
  drive: string;
  segments: string[];
}

function parse(input: string): Parsed | string {
  if (input.length === 0) return "empty path";
  if (input.length > MAX_PATH_LENGTH) return "path too long";
  if (FORBIDDEN_CHARS.test(input)) return "path contains a character that is not allowed";
  const text = input.replace(/\//g, "\\");
  if (text.startsWith("\\")) return "UNC, device and rooted paths are not allowed";
  const drive = /^([A-Za-z]):\\/.exec(text);
  if (!drive) return "path must be absolute and start with a drive letter";
  const rest = text.slice(3);
  if (rest.includes(":")) return "alternate data streams are not allowed";
  const out: string[] = [];
  for (const seg of rest.split("\\")) {
    if (seg === "" || seg === ".") continue;
    if (seg === "..") {
      if (out.length === 0) return "path escapes the drive root";
      out.pop();
      continue;
    }
    if (/[. ]$/.test(seg)) return "segment ends with a dot or space";
    if (RESERVED.test(seg.split(".")[0])) return "reserved device name";
    out.push(seg);
  }
  return { drive: drive[1].toUpperCase(), segments: out };
}

const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

const render = (p: Parsed) => `${p.drive}:\\${p.segments.join("\\")}`;

export interface PathPolicy {
  readonly root: Parsed | undefined;
  readonly rootText: string;
}

/** Parses the configured root. An unusable root yields a policy that refuses every path. */
export function pathPolicy(root: string | undefined): PathPolicy {
  const text = (root ?? "").trim() || DEFAULT_PATH_ROOT;
  const parsed = parse(text);
  if (typeof parsed === "string" || parsed.segments.length === 0) return { root: undefined, rootText: text };
  return { root: parsed, rootText: render(parsed) };
}

export function confinePath(policy: PathPolicy, value: unknown, kind: PathKind, extensions?: string[]): PathResult {
  if (typeof value !== "string") return { ok: false, reason: "path must be a string" };
  if (!policy.root) return { ok: false, reason: "the allowed folder is not configured" };
  const parsed = parse(value);
  if (typeof parsed === "string") return { ok: false, reason: parsed };
  const root = policy.root;
  const inside =
    same(parsed.drive, root.drive) &&
    parsed.segments.length >= root.segments.length &&
    root.segments.every((s, i) => same(s, parsed.segments[i]));
  if (!inside) return { ok: false, reason: `path must be inside ${policy.rootText}` };
  if (kind === "file") {
    if (parsed.segments.length === root.segments.length) return { ok: false, reason: "path must name a file inside the allowed folder" };
    const name = parsed.segments[parsed.segments.length - 1].toLowerCase();
    if (extensions && !extensions.some((e) => name.endsWith(e))) return { ok: false, reason: `file must end in ${extensions.join(" or ")}` };
  }
  return { ok: true, path: render(parsed) };
}

const PREFIX = /^[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}$/;

/** A bare file-name prefix: no separators, no "..", no trailing dot, not a reserved device name. */
export function validPrefix(value: unknown): value is string {
  return typeof value === "string" && PREFIX.test(value) && !value.includes("..") && !value.endsWith(".") && !RESERVED.test(value.split(".")[0]);
}
