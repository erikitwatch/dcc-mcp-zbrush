// The only things a client may reach. Default deny: a skill, backend tool, gateway entry point or argument that is
// not listed here is refused by policy.ts before anything is sent to the PC.
//
// Backend tool names are the dcc-mcp-core names: the skill name with hyphens as underscores, "__", the tool name
// (see src/dcc_mcp_zbrush/skills/*/tools.yaml). The gateway at the upstream origin publishes four entry points
// (search, describe, load_skill, call); backend tools are invoked through `call` with the slug
// "zbrush.<instance id>.<backend tool>".
//
// zbrush-dialog is not offered: its backend is macOS-only and its tools carry force and destructive-confirm flags.

export type PathKind = "file" | "dir";

export interface PathArg {
  /** Argument name, or "variants[].local_path" for an array of objects. */
  name: string;
  kind: PathKind;
  /** File extensions the path must end in (lower case, with dot). */
  extensions?: string[];
}

/** The type an argument must have. Paths are strings checked separately by the path rules. */
export type ArgSpec =
  | { t: "int"; min: number; max: number }
  | { t: "num"; min: number; max: number }
  | { t: "bool" }
  | { t: "enum"; values: readonly string[] }
  | { t: "str"; max: number; pattern?: RegExp }
  | { t: "path" }
  | { t: "numList"; minItems: number; maxItems: number; min: number; max: number }
  | { t: "variants" };

export interface ToolSpec {
  skill: string;
  /** Every argument the tool declares, with its type. Anything else is refused. */
  args: Record<string, ArgSpec>;
  /** Path arguments. Each is required: leaving one out would send ZBrush to its default location. */
  paths: PathArg[];
  /** Arguments that are a bare file-name prefix: no separators, no dots-only segments. */
  prefixes?: string[];
  /** Keys allowed inside each element of the `variants` array, with their types. */
  variantKeys?: Record<string, ArgSpec>;
}

const bool: ArgSpec = { t: "bool" };
const path: ArgSpec = { t: "path" };
const noArgs: ToolSpec["args"] = {};

export const TOOLS: Record<string, ToolSpec> = {
  // dcc-mcp-core's built-in, read-only job poller: reports on a job started with meta.dcc.async=true.
  jobs_get_status: {
    skill: "dcc-mcp-core",
    args: { job_id: { t: "str", max: 36, pattern: /^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$/ }, include_result: bool, include_logs: bool },
    paths: [],
  },
  zbrush_scripting__get_session_info: { skill: "zbrush-scripting", args: noArgs, paths: [] },
  zbrush_scene__get_scene_info: { skill: "zbrush-scene", args: noArgs, paths: [] },
  zbrush_scene__list_subtools: { skill: "zbrush-scene", args: noArgs, paths: [] },
  zbrush_subtool__select_subtool: { skill: "zbrush-subtool", args: { index: { t: "int", min: 0, max: 100000 } }, paths: [] },
  zbrush_subtool__get_subtool_status: { skill: "zbrush-subtool", args: { index: { t: "int", min: 0, max: 100000 } }, paths: [] },
  zbrush_subtool__inspect_active_mesh: { skill: "zbrush-subtool", args: noArgs, paths: [] },
  zbrush_subtool__remesh_active_subtool: {
    skill: "zbrush-subtool",
    args: { target_face_count: { t: "int", min: 100, max: 10_000_000 }, duplicate: bool },
    paths: [],
  },
  zbrush_subtool__refine_active_subtool: {
    skill: "zbrush-subtool",
    args: { subdivision_levels: { t: "int", min: 1, max: 4 }, polish: { t: "num", min: -100, max: 100 }, inflate: { t: "num", min: -100, max: 100 } },
    paths: [],
  },
  zbrush_subtool__bake_active_subtool_map: {
    skill: "zbrush-subtool",
    args: {
      map_type: { t: "enum", values: ["normal", "displacement"] },
      output_path: path,
      width: { t: "int", min: 64, max: 16384 },
      height: { t: "int", min: 64, max: 16384 },
      smooth: bool,
      border: { t: "int", min: 0, max: 16 },
    },
    paths: [{ name: "output_path", kind: "file", extensions: [".tif", ".tiff"] }],
  },
  zbrush_brush__create_wrinkle_brush: {
    skill: "zbrush-brush",
    args: { output_path: path },
    paths: [{ name: "output_path", kind: "file", extensions: [".zbp"] }],
  },
  zbrush_brush__load_wrinkle_brush: {
    skill: "zbrush-brush",
    args: { brush_path: path },
    paths: [{ name: "brush_path", kind: "file", extensions: [".zbp"] }],
  },
  zbrush_viewport__capture_turntable: {
    skill: "zbrush-viewport",
    args: {
      output_dir: path,
      angles: { t: "numList", minItems: 1, maxItems: 72, min: -360, max: 360 },
      prefix: { t: "str", max: 64 },
      bpr_render: bool,
      polyframe: bool,
    },
    paths: [{ name: "output_dir", kind: "dir" }],
    prefixes: ["prefix"],
  },
  zbrush_interchange__export_active_subtool_obj: {
    skill: "zbrush-interchange",
    args: { output_path: path },
    paths: [{ name: "output_path", kind: "file", extensions: [".obj"] }],
  },
  zbrush_import_to_scene__import_to_scene: {
    skill: "zbrush-import-to-scene",
    args: {
      // The first character cannot be a dot, so "." and ".." never match.
      asset_id: { t: "str", max: 128, pattern: /^[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}$/ },
      variants: { t: "variants" },
      unit_hint: { t: "enum", values: ["meter", "centimeter", "inch", "unitless"] },
      up_axis: { t: "enum", values: ["y", "z"] },
      material_mode: { t: "enum", values: ["as_authored", "default_gray", "skip"] },
    },
    paths: [{ name: "variants[].local_path", kind: "file", extensions: [".obj"] }],
    variantKeys: { local_path: path, format: { t: "enum", values: ["obj"] }, preferred: bool },
  },
};

/** Skills a client may load. zbrush-scripting (execute_python) and zbrush-dialog are deliberately absent. */
export const LOADABLE_SKILLS: ReadonlySet<string> = new Set([
  "zbrush-scene",
  "zbrush-subtool",
  "zbrush-brush",
  "zbrush-viewport",
  "zbrush-interchange",
  "zbrush-import-to-scene",
]);

/** The gateway's own entry points a client may use, in the order tools/list shows them. */
export const GATEWAY_TOOLS: readonly string[] = ["search", "describe", "load_skill", "call"];

/** Arguments each gateway entry point may carry. Output-format switches are not among them: replies stay JSON. */
export const GATEWAY_ARGS: Record<string, readonly string[]> = {
  search: ["kind", "query", "dcc_type", "dcc", "limit", "mode", "tags", "tags_any"],
  describe: ["tool_slug", "skill_name"],
  load_skill: ["skill_name", "skill_names", "activate_groups", "dcc", "dcc_type"],
  call: ["tool_slug", "arguments", "meta", "calls", "stop_on_error"],
};

export const MAX_BATCH_CALLS = 25;

const SLUG = /^zbrush\.([0-9A-Fa-f]{4,32}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})\.([A-Za-z0-9_-]{1,64})$/;

/** The backend tool a gateway slug names, or undefined when it is not a well-formed zbrush slug. */
export function backendToolOfSlug(slug: unknown): string | undefined {
  if (typeof slug !== "string") return undefined;
  const m = SLUG.exec(slug);
  return m ? m[2] : undefined;
}

export const isAllowedBackendTool = (name: string): boolean => Object.prototype.hasOwnProperty.call(TOOLS, name);

/** Case-folded with "-" and "_" treated as the same character, for comparing names found in replies. */
export const foldName = (s: string): string => s.toLowerCase().replace(/-/g, "_");

/** Folded names of every tool and skill a reply may mention. */
export const ALLOWED_FOLDED_NAMES: ReadonlySet<string> = new Set([
  ...Object.keys(TOOLS).map(foldName),
  ...[...LOADABLE_SKILLS].map(foldName),
]);
