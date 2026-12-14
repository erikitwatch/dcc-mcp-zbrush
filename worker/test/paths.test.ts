// Path confinement: every file or folder argument must resolve inside ALLOWED_PATH_ROOT.

import assert from "node:assert/strict";
import { before, beforeEach, describe, it } from "node:test";
import { confinePath, pathPolicy, validPrefix } from "../src/paths";
import { call, installFakes, makeEnv, mcpPost, quiet, resetAll, signToken, slug, upstream } from "./helpers";

const policy = pathPolicy("C:\\ZBrushMCP\\");
const file = (p: unknown, ext = [".obj"]) => confinePath(policy, p, "file", ext);

describe("confinePath", () => {
  it("accepts paths inside the root and returns the normalized form", () => {
    assert.deepEqual(file("C:\\ZBrushMCP\\a.obj"), { ok: true, path: "C:\\ZBrushMCP\\a.obj" });
    assert.deepEqual(file("c:/zbrushmcp/Sub/a.OBJ"), { ok: true, path: "C:\\zbrushmcp\\Sub\\a.OBJ" });
    assert.deepEqual(file("C:\\ZBrushMCP\\sub\\..\\a.obj"), { ok: true, path: "C:\\ZBrushMCP\\a.obj" });
    assert.deepEqual(file("C:\\ZBrushMCP\\.\\sub\\\\a.obj"), { ok: true, path: "C:\\ZBrushMCP\\sub\\a.obj" });
  });

  it("accepts the root itself only for directories", () => {
    assert.equal(confinePath(policy, "C:\\ZBrushMCP", "dir").ok, true);
    assert.equal(confinePath(policy, "C:/ZBrushMCP/", "dir").ok, true);
    assert.equal(file("C:\\ZBrushMCP\\").ok, false);
  });

  const refused: [string, unknown][] = [
    ["parent traversal", "C:\\ZBrushMCP\\..\\Windows\\a.obj"],
    ["deep traversal", "C:\\ZBrushMCP\\a\\..\\..\\..\\a.obj"],
    ["forward-slash traversal", "C:/ZBrushMCP/../a.obj"],
    ["mixed slash traversal", "C:\\ZBrushMCP/..\\a.obj"],
    ["traversal past the drive root", "C:\\..\\..\\a.obj"],
    ["sibling folder with the same prefix", "C:\\ZBrushMCP2\\a.obj"],
    ["sibling folder with a suffix", "C:\\ZBrushMCP.evil\\a.obj"],
    ["other drive", "D:\\ZBrushMCP\\a.obj"],
    ["relative path", "a.obj"],
    ["relative path with traversal", "..\\a.obj"],
    ["drive-relative path", "C:a.obj"],
    ["rooted without a drive", "\\ZBrushMCP\\a.obj"],
    ["UNC share", "\\\\server\\share\\a.obj"],
    ["UNC share with forward slashes", "//server/share/a.obj"],
    ["extended-length prefix", "\\\\?\\C:\\ZBrushMCP\\a.obj"],
    ["extended-length prefix, forward slashes", "//?/C:/ZBrushMCP/a.obj"],
    ["device prefix", "\\\\.\\C:\\ZBrushMCP\\a.obj"],
    ["NT object prefix", "\\??\\C:\\ZBrushMCP\\a.obj"],
    ["UNC to localhost admin share", "\\\\localhost\\C$\\ZBrushMCP\\a.obj"],
    ["alternate data stream", "C:\\ZBrushMCP\\a.obj:evil"],
    ["8.3 short name", "C:\\ZBRUSH~1\\a.obj"],
    ["trailing dot in a folder", "C:\\ZBrushMCP.\\a.obj"],
    ["trailing space in a folder", "C:\\ZBrushMCP \\a.obj"],
    ["reserved device name", "C:\\ZBrushMCP\\NUL.obj"],
    ["reserved device name with extension", "C:\\ZBrushMCP\\com1.txt.obj"],
    ["wildcard", "C:\\ZBrushMCP\\*.obj"],
    ["control character", "C:\\ZBrushMCP\\a\u0000.obj"],
    ["line break", "C:\\ZBrushMCP\\a\n.obj"],
    ["non-ASCII look-alike", "C:\\ZBrushMCP\\\u212a.obj"],
    ["wrong extension", "C:\\ZBrushMCP\\a.exe"],
    ["empty", ""],
    ["not a string", 42],
    ["too long", `C:\\ZBrushMCP\\${"a".repeat(300)}.obj`],
  ];
  for (const [label, value] of refused) it(`refuses ${label}`, () => assert.equal(file(value).ok, false, String(value)));

  it("refuses everything when the root itself is unusable", () => {
    for (const root of ["relative", "\\\\server\\share", "C:\\", "C:\\..\\x"]) {
      assert.equal(confinePath(pathPolicy(root), "C:\\ZBrushMCP\\a.obj", "file", [".obj"]).ok, false, root);
    }
  });

  it("follows a configured root", () => {
    const p = pathPolicy("D:/Work/Zb");
    assert.equal(confinePath(p, "d:\\work\\zb\\x.obj", "file", [".obj"]).ok, true);
    assert.equal(confinePath(p, "C:\\ZBrushMCP\\x.obj", "file", [".obj"]).ok, false);
  });
});

describe("validPrefix", () => {
  it("accepts plain prefixes", () => assert.ok(["turn", "zbrush-turntable", "a_b.c"].every(validPrefix)));
  it("refuses separators, traversal and odd names", () => {
    for (const v of ["a/b", "a\\b", "..", "a..b", ".hidden", "name.", "C:x", "nul", "", "a".repeat(65), 7]) assert.equal(validPrefix(v), false, String(v));
  });
});

describe("path arguments through the Worker", () => {
  before(async () => {
    await installFakes();
  });
  beforeEach(() => resetAll());
  const env = makeEnv();
  const run = async (tool: string, args: unknown) => {
    const token = await signToken();
    const res = await quiet(() => mcpPost(env, token, call("call", { tool_slug: slug(tool), arguments: args })));
    return { status: res.status, body: (await res.json()) as any };
  };

  const cases: [string, Record<string, unknown>][] = [
    ["zbrush_interchange__export_active_subtool_obj", { output_path: "C:\\ZBrushMCP\\..\\x.obj" }],
    ["zbrush_subtool__bake_active_subtool_map", { map_type: "normal", output_path: "\\\\server\\share\\x.tif" }],
    ["zbrush_brush__create_wrinkle_brush", { output_path: "C:\\Users\\Public\\x.ZBP" }],
    ["zbrush_brush__load_wrinkle_brush", { brush_path: "//?/C:/ZBrushMCP/x.ZBP" }],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\Windows" }],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP", prefix: "..\\..\\evil" }],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a", variants: [{ local_path: "C:\\ZBrushMCP\\ok.obj" }, { local_path: "C:\\secret\\x.obj" }] }],
    ["zbrush_dialog__get_active_dialog", { output_dir: "C:\\Windows\\Temp" }],
    ["zbrush_dialog__click_dialog_button", { button_name: "OK", output_dir: "D:\\x" }],
  ];
  for (const [tool, args] of cases) {
    it(`refuses ${tool} ${JSON.stringify(args)} without contacting the PC`, async () => {
      const { body } = await run(tool, args);
      assert.equal(body.error.code, -32602);
      assert.equal(upstream.calls.length, 0);
    });
  }

  it("forwards the normalized path, not the original text", async () => {
    await run("zbrush_interchange__export_active_subtool_obj", { output_path: "c:/zbrushmcp/./sub/../out.obj" });
    assert.equal(upstream.calls.length, 1);
    assert.equal(upstream.calls[0].body.params.arguments.arguments.output_path, "C:\\zbrushmcp\\out.obj");
  });

  it("forwards every variant of an import after checking each one", async () => {
    await run("zbrush_import_to_scene__import_to_scene", { asset_id: "a", variants: [{ local_path: "C:/ZBrushMCP/a.obj", preferred: true }] });
    assert.equal(upstream.calls[0].body.params.arguments.arguments.variants[0].local_path, "C:\\ZBrushMCP\\a.obj");
  });

  it("applies the same check to a tool called directly by name", async () => {
    const token = await signToken();
    const res = await quiet(() => mcpPost(env, token, call("zbrush_interchange__export_active_subtool_obj", { output_path: "C:\\x.obj" })));
    assert.equal(((await res.json()) as any).error.code, -32602);
    assert.equal(upstream.calls.length, 0);
  });

  it("refuses every path when ALLOWED_PATH_ROOT is broken", async () => {
    const token = await signToken();
    const res = await quiet(() => mcpPost(makeEnv({ ALLOWED_PATH_ROOT: "oops" }), token, call("call", { tool_slug: slug("zbrush_interchange__export_active_subtool_obj"), arguments: { output_path: "C:\\ZBrushMCP\\x.obj" } })));
    assert.equal(((await res.json()) as any).error.code, -32602);
    assert.equal(upstream.calls.length, 0);
  });
});
