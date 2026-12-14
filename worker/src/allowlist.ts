// The only things a client may reach. Default deny: a skill, backend tool, gateway entry point or argument that is
// not listed here is refused by policy.ts before anything is sent to the PC.
//
// Backend tool names are the dcc-mcp-core names: the skill name with hyphens as underscores, "__", the tool name
// (see src/dcc_mcp_zbrush/skills/*/tools.yaml). The gateway at the upstream origin publishes four entry points
// (search, describe, load_skill, call); backend tools are invoked through `call` with the slug
// "zbrush.<instance id>.<backend tool>".

export type PathKind = "file" | "dir";

export interface PathArg {
  /** Argument name, or "variants[].local_path" for an array of objects. */
  name: string;
  kind: PathKind;
  /** File extensions the path must end in (lower case, with dot). */
  extensions?: string[];
  required: boolean;
}

export interface ToolSpec {
  skill: string;
  /** Every argument the tool declares. Anything else is refused. */
  args: string[];
  paths: PathArg[];
  /** Arguments that are a bare file-name prefix: no separators, no dots-only segments. */
  prefixes?: string[];
  /** Keys allowed inside each element of the `variants` array. */
  variantKeys?: string[];
  /** Arguments that must be a UUID (core job ids). */
  uuids?: string[];
}

const noArgs: ToolSpec["args"] = [];

export const TOOLS: Record<string, ToolSpec> = {
  // dcc-mcp-core's built-in, read-only job poller: reports on a job started with meta.dcc.async=true.
  jobs_get_status: { skill: "dcc-mcp-core", args: ["job_id", "include_result", "include_logs"], paths: [], uuids: ["job_id"] },
  zbrush_scripting__get_session_info: { skill: "zbrush-scripting", args: noArgs, paths: [] },
  zbrush_scene__get_scene_info: { skill: "zbrush-scene", args: noArgs, paths: [] },
  zbrush_scene__list_subtools: { skill: "zbrush-scene", args: noArgs, paths: [] },
  zbrush_subtool__select_subtool: { skill: "zbrush-subtool", args: ["index"], paths: [] },
  zbrush_subtool__get_subtool_status: { skill: "zbrush-subtool", args: ["index"], paths: [] },
  zbrush_subtool__inspect_active_mesh: { skill: "zbrush-subtool", args: noArgs, paths: [] },
  zbrush_subtool__remesh_active_subtool: { skill: "zbrush-subtool", args: ["target_face_count", "duplicate"], paths: [] },
  zbrush_subtool__refine_active_subtool: { skill: "zbrush-subtool", args: ["subdivision_levels", "polish", "inflate"], paths: [] },
  zbrush_subtool__bake_active_subtool_map: {
    skill: "zbrush-subtool",
    args: ["map_type", "output_path", "width", "height", "smooth", "border"],
    paths: [{ name: "output_path", kind: "file", extensions: [".tif", ".tiff"], required: true }],
  },
  zbrush_brush__create_wrinkle_brush: {
    skill: "zbrush-brush",
    args: ["output_path"],
    paths: [{ name: "output_path", kind: "file", extensions: [".zbp"], required: true }],
  },
  zbrush_brush__load_wrinkle_brush: {
    skill: "zbrush-brush",
    args: ["brush_path"],
    paths: [{ name: "brush_path", kind: "file", extensions: [".zbp"], required: true }],
  },
  zbrush_viewport__capture_turntable: {
    skill: "zbrush-viewport",
    args: ["output_dir", "angles", "prefix", "bpr_render", "polyframe"],
    paths: [{ name: "output_dir", kind: "dir", required: true }],
    prefixes: ["prefix"],
  },
  zbrush_interchange__export_active_subtool_obj: {
    skill: "zbrush-interchange",
    args: ["output_path"],
    paths: [{ name: "output_path", kind: "file", extensions: [".obj"], required: true }],
  },
  zbrush_import_to_scene__import_to_scene: {
    skill: "zbrush-import-to-scene",
    args: ["asset_id", "variants", "unit_hint", "up_axis", "material_mode"],
    paths: [{ name: "variants[].local_path", kind: "file", extensions: [".obj"], required: true }],
    variantKeys: ["local_path", "format", "preferred"],
  },
  zbrush_dialog__get_active_dialog: {
    skill: "zbrush-dialog",
    args: ["force_capture", "process_id", "output_dir", "probe_timeout_secs"],
    paths: [{ name: "output_dir", kind: "dir", required: false }],
  },
  zbrush_dialog__click_dialog_button: {
    skill: "zbrush-dialog",
    args: ["button_name", "match", "force", "allow_destructive", "process_id", "output_dir", "probe_timeout_secs"],
    paths: [{ name: "output_dir", kind: "dir", required: false }],
  },
};

/** Skills a client may load. zbrush-scripting (execute_python) is deliberately absent. */
export const LOADABLE_SKILLS: ReadonlySet<string> = new Set([
  "zbrush-scene",
  "zbrush-subtool",
  "zbrush-brush",
  "zbrush-viewport",
  "zbrush-interchange",
  "zbrush-import-to-scene",
  "zbrush-dialog",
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
