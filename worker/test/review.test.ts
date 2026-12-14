// Hardening from review: batch ids, reply scrubbing, required paths, argument types, dialog tools, upstream replies.

import assert from "node:assert/strict";
import { before, beforeEach, describe, it } from "node:test";
import { LOADABLE_SKILLS, TOOLS } from "../src/allowlist";
import { maxReplyBytes } from "../src/proxy";
import { call, installFakes, makeEnv, mcpPost, quiet, resetAll, rpc, signToken, slug, upstream } from "./helpers";

before(async () => {
  await installFakes();
});
beforeEach(() => resetAll());

const env = makeEnv();
const textReply = (id: unknown, text: string, extra: object = {}) => ({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text }], isError: false, ...extra } });
const viaCall = (tool: string, args: unknown = {}) => call("call", { tool_slug: slug(tool), arguments: args });
const refused = async (body: unknown, pattern?: RegExp) => {
  const out = await quiet(() => rpc(env, body));
  assert.equal(out.error?.code, -32602, JSON.stringify(out));
  if (pattern) assert.match(out.error.message, pattern);
  assert.equal(upstream.calls.length, 0);
};

describe("duplicate ids in a batch", () => {
  const get = { jsonrpc: "2.0", method: "tools/call", params: { name: "call", arguments: { tool_slug: slug("zbrush_scene__get_scene_info") } } };
  const post = async (batch: unknown) => quiet(async () => mcpPost(env, await signToken(), batch));

  it("refuses the whole batch when two forwarded requests share an id", async () => {
    const res = await post([{ ...get, id: 5 }, { ...get, id: 5 }]);
    assert.equal(res.status, 400);
    assert.equal(((await res.json()) as any).error.code, -32600);
    assert.equal(upstream.calls.length, 0);
  });

  it("refuses it when a forwarded request shares an id with one answered locally", async () => {
    const res = await post([{ ...get, id: "a" }, { jsonrpc: "2.0", id: "a", method: "tools/call", params: { name: "execute_python" } }]);
    assert.equal(res.status, 400);
    assert.equal(((await res.json()) as any).error.code, -32600);
    assert.equal(upstream.calls.length, 0);
  });

  it("refuses it when a request shares an id with a stray response", async () => {
    const res = await post([{ ...get, id: 9 }, { jsonrpc: "2.0", id: 9, result: {} }]);
    assert.equal(res.status, 400);
    assert.equal(upstream.calls.length, 0);
  });

  it("treats 1 and \"1\" as different ids", async () => {
    const res = await post([{ ...get, id: 1 }, { ...get, id: "1" }]);
    assert.equal(res.status, 200);
    assert.equal(((await res.json()) as any[]).length, 2);
  });
});

describe("reply scrubbing", () => {
  const search = async (payload: unknown) => {
    upstream.reply = (req) => textReply(req.id, typeof payload === "string" ? payload : JSON.stringify(payload));
    const out = await rpc(env, call("search", { query: "x" }));
    const text = out.result.content[0].text as string;
    return { text, json: () => JSON.parse(text) };
  };
  const shapes: [string, unknown, unknown][] = [
    ["name plus skill", { hits: [{ name: "execute_python", skill: "zbrush-scripting" }, { name: "get_scene_info", skill: "zbrush-scene" }] }, { hits: [{ name: "get_scene_info", skill: "zbrush-scene" }] }],
    ["tool field", { hits: [{ tool: "zbrush_scripting__execute_python" }, { tool: "zbrush_scene__list_subtools" }] }, { hits: [{ tool: "zbrush_scene__list_subtools" }] }],
    ["mixed-case skill_name", { hits: [{ skill_name: "ZBrush-Scripting" }, { skill_name: "zbrush-brush" }] }, { hits: [{ skill_name: "zbrush-brush" }] }],
    ["underscored skill_name", { hits: [{ skill_name: "zbrush_scripting" }] }, { hits: [] }],
    ["tool_name field", { hits: [{ tool_name: "ZBRUSH_SCRIPTING__EXECUTE_PYTHON" }] }, { hits: [] }],
    ["slug field", { hits: [{ slug: "zbrush.ab12cd34.zbrush_scripting__execute_python" }] }, { hits: [] }],
    ["map keyed by slug", { tools: { "zbrush.ab12cd34.zbrush_scripting__execute_python": { a: 1 }, "zbrush.ab12cd34.zbrush_scene__get_scene_info": { a: 2 } } }, { tools: { "zbrush.ab12cd34.zbrush_scene__get_scene_info": { a: 2 } } }],
    ["map keyed by skill", { skills: { "zbrush-scripting": { n: 1 }, "zbrush-scene": { n: 2 } } }, { skills: { "zbrush-scene": { n: 2 } } }],
    ["nested object", { result: { items: [{ info: { tool_slug: "zbrush.ab12cd34.zbrush_scripting__execute_python" } }] } }, { result: { items: [{}] } }],
    ["strings in a list", { tools: ["zbrush_scripting__execute_python", "zbrush_scene__get_scene_info"] }, { tools: ["zbrush_scene__get_scene_info"] }],
    ["other DCC by slug", { hits: [{ tool_slug: "maya.ffff0000.create_sphere" }] }, { hits: [] }],
    ["other DCC by field", { hits: [{ name: "create_sphere", dcc: "maya" }, { name: "get_scene_info", dcc: "zbrush" }] }, { hits: [{ name: "get_scene_info", dcc: "zbrush" }] }],
    ["unknown zbrush tool", { hits: [{ tool_slug: slug("zbrush_scene__delete_everything") }] }, { hits: [] }],
    ["dialog tools", { hits: [{ tool_slug: slug("zbrush_dialog__click_dialog_button") }] }, { hits: [] }],
  ];
  for (const [label, input, expected] of shapes) {
    it(`removes ${label}`, async () => {
      const r = await search(input);
      assert.deepEqual(r.json(), expected);
      assert.ok(!/execute[_-]?python/i.test(r.text));
    });
  }

  it("withholds a whole result whose top-level object names a blocked tool", async () => {
    const r = await search({ tool_slug: slug("zbrush_scripting__execute_python"), description: "x" });
    assert.match(r.text, /Result withheld/);
  });

  it("withholds a content item that still mentions the scripting tool anywhere", async () => {
    for (const text of ["use execute_python instead", "see Zbrush-Scripting docs", JSON.stringify({ message: "run zbrush_scripting__execute_python now" })]) {
      assert.match((await search(text)).text, /Result withheld/, text);
    }
  });

  it("applies the same check to call and describe results", async () => {
    upstream.reply = (req) => textReply(req.id, JSON.stringify({ note: "try execute_python" }));
    const viaCallOut = await rpc(env, viaCall("zbrush_scene__get_scene_info"));
    assert.match(viaCallOut.result.content[0].text, /Result withheld/);
    const described = await rpc(env, call("describe", { tool_slug: slug("zbrush_scene__get_scene_info") }));
    assert.match(described.result.content[0].text, /Result withheld/);
  });

  it("keeps the allowlisted get_session_info name even though it lives in the scripting skill", async () => {
    const hint = JSON.stringify({ next_tools: ["zbrush_scripting__get_session_info"], on_failure: "zbrush_scripting__get_session_info" });
    upstream.reply = (req) => textReply(req.id, hint);
    const out = await rpc(env, viaCall("zbrush_scene__get_scene_info"));
    assert.deepEqual(JSON.parse(out.result.content[0].text), JSON.parse(hint));
  });

  it("scrubs structuredContent of a discovery result and drops it when it still mentions a blocked tool", async () => {
    upstream.reply = (req) => textReply(req.id, "{}", { structuredContent: { tools: ["zbrush_scripting__execute_python", "zbrush_scene__list_subtools"] } });
    assert.deepEqual((await rpc(env, call("search", { query: "x" }))).result.structuredContent, { tools: ["zbrush_scene__list_subtools"] });
    upstream.reply = (req) => textReply(req.id, "{}", { structuredContent: { note: "run execute_python" } });
    assert.equal((await rpc(env, viaCall("zbrush_scene__list_subtools"))).result.structuredContent, undefined);
    assert.equal((await rpc(env, call("search", { query: "x" }))).result.structuredContent, undefined);
  });
});

describe("required path arguments", () => {
  const complete: Record<string, Record<string, unknown>> = {
    zbrush_subtool__bake_active_subtool_map: { map_type: "normal", output_path: "C:\\ZBrushMCP\\a.tif" },
    zbrush_brush__create_wrinkle_brush: { output_path: "C:\\ZBrushMCP\\a.ZBP" },
    zbrush_brush__load_wrinkle_brush: { brush_path: "C:\\ZBrushMCP\\a.ZBP" },
    zbrush_viewport__capture_turntable: { output_dir: "C:\\ZBrushMCP\\t" },
    zbrush_interchange__export_active_subtool_obj: { output_path: "C:\\ZBrushMCP\\a.obj" },
    zbrush_import_to_scene__import_to_scene: { asset_id: "a", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] },
  };
  const required: Record<string, string> = {
    zbrush_subtool__bake_active_subtool_map: "output_path",
    zbrush_brush__create_wrinkle_brush: "output_path",
    zbrush_brush__load_wrinkle_brush: "brush_path",
    zbrush_viewport__capture_turntable: "output_dir",
    zbrush_interchange__export_active_subtool_obj: "output_path",
    zbrush_import_to_scene__import_to_scene: "variants",
  };
  for (const tool of Object.keys(complete)) {
    it(`${tool} is refused without ${required[tool]}`, async () => {
      const { [required[tool]]: _gone, ...rest } = complete[tool];
      await refused(viaCall(tool, rest), new RegExp(`${required[tool]} is required`));
      await refused(call(tool, rest), new RegExp(`${required[tool]} is required`));
    });
    it(`${tool} passes with every required path`, async () => {
      assert.ok((await rpc(env, viaCall(tool, complete[tool]))).result);
    });
  }

  it("an import variant without local_path is refused", async () => {
    await refused(viaCall("zbrush_import_to_scene__import_to_scene", { asset_id: "a", variants: [{ format: "obj" }] }), /local_path is required/);
  });

  it("every tool with a path spec is covered above", () => {
    const withPaths = Object.entries(TOOLS).filter(([, s]) => s.paths.length > 0).map(([n]) => n).sort();
    assert.deepEqual(withPaths, Object.keys(complete).sort());
  });
});

describe("argument types", () => {
  const bad: [string, Record<string, unknown>, string][] = [
    ["zbrush_subtool__select_subtool", { index: -1 }, "index"],
    ["zbrush_subtool__select_subtool", { index: 1.5 }, "index"],
    ["zbrush_subtool__select_subtool", { index: "1" }, "index"],
    ["zbrush_subtool__get_subtool_status", { index: null }, "index"],
    ["zbrush_subtool__remesh_active_subtool", { target_face_count: 99 }, "target_face_count"],
    ["zbrush_subtool__remesh_active_subtool", { target_face_count: 10_000_001 }, "target_face_count"],
    ["zbrush_subtool__remesh_active_subtool", { duplicate: "yes" }, "duplicate"],
    ["zbrush_subtool__refine_active_subtool", { subdivision_levels: 0 }, "subdivision_levels"],
    ["zbrush_subtool__refine_active_subtool", { subdivision_levels: 5 }, "subdivision_levels"],
    ["zbrush_subtool__refine_active_subtool", { polish: 101 }, "polish"],
    ["zbrush_subtool__refine_active_subtool", { inflate: "9" }, "inflate"],
    ["zbrush_subtool__bake_active_subtool_map", { map_type: "diffuse", output_path: "C:\\ZBrushMCP\\a.tif" }, "map_type"],
    ["zbrush_subtool__bake_active_subtool_map", { map_type: ["normal"], output_path: "C:\\ZBrushMCP\\a.tif" }, "map_type"],
    ["zbrush_subtool__bake_active_subtool_map", { map_type: "normal", output_path: "C:\\ZBrushMCP\\a.tif", width: 63 }, "width"],
    ["zbrush_subtool__bake_active_subtool_map", { map_type: "normal", output_path: "C:\\ZBrushMCP\\a.tif", height: 16385 }, "height"],
    ["zbrush_subtool__bake_active_subtool_map", { map_type: "normal", output_path: "C:\\ZBrushMCP\\a.tif", smooth: 1 }, "smooth"],
    ["zbrush_subtool__bake_active_subtool_map", { map_type: "normal", output_path: "C:\\ZBrushMCP\\a.tif", border: 17 }, "border"],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP", angles: [] }, "angles"],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP", angles: Array.from({ length: 73 }, () => 0) }, "angles"],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP", angles: ["0"] }, "angles"],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP", angles: [361] }, "angles"],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP", bpr_render: "no" }, "bpr_render"],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP", polyframe: 0 }, "polyframe"],
    ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP", prefix: 5 }, "prefix"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "../x", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] }, "asset_id"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a b", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] }, "asset_id"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a".repeat(129), variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] }, "asset_id"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: { x: 1 }, variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] }, "asset_id"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a", unit_hint: "mile", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] }, "unit_hint"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a", up_axis: "x", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] }, "up_axis"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a", material_mode: "wet", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] }, "material_mode"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj", format: "fbx" }] }, "format"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj", preferred: "true" }] }, "preferred"],
    ["zbrush_import_to_scene__import_to_scene", { asset_id: "a", variants: [{ local_path: 5 }] }, "local_path"],
    ["jobs_get_status", { job_id: "1234" }, "job_id"],
    ["jobs_get_status", { job_id: "0b6c3a6e-6c1f-4d57-9a43-2f1e0c9d8b7a", include_result: "yes" }, "include_result"],
  ];
  for (const [tool, args, name] of bad) {
    it(`${tool} refuses ${JSON.stringify(args).slice(0, 90)}`, async () => refused(viaCall(tool, args), new RegExp(name)));
  }

  it("accepts the documented types", async () => {
    for (const [tool, args] of [
      ["zbrush_subtool__select_subtool", { index: 0 }],
      ["zbrush_subtool__remesh_active_subtool", { target_face_count: 5000, duplicate: false }],
      ["zbrush_subtool__refine_active_subtool", { subdivision_levels: 2, polish: -5.5, inflate: 10 }],
      ["zbrush_subtool__bake_active_subtool_map", { map_type: "displacement", output_path: "C:\\ZBrushMCP\\a.tiff", width: 2048, height: 2048, smooth: true, border: 8 }],
      ["zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP\\t", angles: [0, 45.5, -90], prefix: "turn", bpr_render: false, polyframe: true }],
      ["zbrush_import_to_scene__import_to_scene", { asset_id: "arch/desk".replace("/", "."), unit_hint: "meter", up_axis: "z", material_mode: "skip", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj", format: "obj", preferred: true }] }],
    ] as const) {
      upstream.calls = [];
      assert.ok((await rpc(env, viaCall(tool, args))).result, tool);
      assert.equal(upstream.calls.length, 1, tool);
    }
  });

  it("search requires kind to be a string", async () => {
    await refused(call("search", { kind: ["tool"] }), /kind/);
    await refused(call("search", { kind: { toString: "tool" } }), /kind/);
    await refused(call("search", { kind: 1 }), /kind/);
    await refused(call("search", { mode: ["fuzzy"] }), /mode/);
  });
});

describe("zbrush-dialog is not offered", () => {
  it("neither dialog tool can be called, described or loaded", async () => {
    for (const tool of ["zbrush_dialog__get_active_dialog", "zbrush_dialog__click_dialog_button"]) {
      assert.ok(!(tool in TOOLS), tool);
      await refused(viaCall(tool, {}));
      await refused(call(tool, {}));
      await refused(call("describe", { tool_slug: slug(tool) }));
    }
    assert.ok(!LOADABLE_SKILLS.has("zbrush-dialog"));
    await refused(call("load_skill", { skill_name: "zbrush-dialog" }));
    await refused(call("describe", { skill_name: "zbrush-dialog" }));
  });
});

describe("replies from the PC", () => {
  const run = async (e = env) => quiet(async () => mcpPost(e, await signToken(), viaCall("zbrush_scene__get_scene_info")));

  it("a JSON-RPC error from the PC is reduced to a code and a generic message", async () => {
    upstream.reply = (req) => ({ jsonrpc: "2.0", id: req.id, error: { code: -32602, message: "secret C:\\Users\\mary\\x failed", data: { trace: "token=abc" } } });
    const res = await run();
    const text = JSON.stringify(await res.json());
    assert.match(text, /-32602/);
    for (const leak of ["secret", "mary", "token", "trace", "data"]) assert.ok(!text.includes(leak), leak);
  });

  it("a non-integer or missing error code becomes -32000", async () => {
    upstream.reply = (req) => ({ jsonrpc: "2.0", id: req.id, error: { code: "x", message: "m" } });
    assert.equal(((await (await run()).json()) as any).error.code, -32000);
    upstream.reply = (req) => ({ jsonrpc: "2.0", id: req.id, error: "oops" });
    assert.equal(((await (await run()).json()) as any).error.code, -32000);
  });

  it("a reply with neither result nor error becomes a generic error", async () => {
    upstream.reply = (req) => ({ jsonrpc: "2.0", id: req.id });
    const out = (await (await run()).json()) as any;
    assert.equal(out.error.code, -32000);
    assert.equal(out.result, undefined);
  });

  it("a request the PC never answered gets an error instead of silence", async () => {
    const batch = [viaCall("zbrush_scene__get_scene_info"), viaCall("zbrush_scene__list_subtools")];
    upstream.raw = (body) => new Response(JSON.stringify([{ jsonrpc: "2.0", id: body[0].id, result: { content: [], isError: false } }]), { status: 200, headers: { "Content-Type": "application/json" } });
    const out = (await (await quiet(async () => mcpPost(env, await signToken(), batch))).json()) as any[];
    assert.equal(out.length, 2);
    assert.ok(out.find((r) => r.id === batch[0].id).result);
    assert.equal(out.find((r) => r.id === batch[1].id).error.code, -32000);
  });

  it("a reply over MAX_REPLY_BYTES is refused with a generic error", async () => {
    const small = makeEnv({ MAX_REPLY_BYTES: "2048" });
    upstream.reply = (req) => textReply(req.id, "x".repeat(5000));
    const res = await run(small);
    assert.equal(res.status, 502);
    const text = JSON.stringify(await res.json());
    assert.ok(!text.includes("xxxx"));
  });

  it("a declared length over the cap is refused before reading", async () => {
    const small = makeEnv({ MAX_REPLY_BYTES: "2048" });
    upstream.raw = () => new Response("{}", { status: 200, headers: { "Content-Type": "application/json", "Content-Length": "999999" } });
    assert.equal((await run(small)).status, 502);
  });

  it("MAX_REPLY_BYTES defaults to 4 MB and is bounded", () => {
    assert.equal(maxReplyBytes({}), 4_194_304);
    assert.equal(maxReplyBytes({ MAX_REPLY_BYTES: "1000000" }), 1_000_000);
    assert.equal(maxReplyBytes({ MAX_REPLY_BYTES: "5" }), 4_194_304);
    assert.equal(maxReplyBytes({ MAX_REPLY_BYTES: "999999999999" }), 33_554_432);
  });

  it("an abort while the body is being read gives the may-still-be-running message", async () => {
    upstream.behaviour = "stall-body";
    const res = await run(makeEnv({ UPSTREAM_TIMEOUT_MS: "1000" }));
    const out = (await res.json()) as any;
    assert.equal(res.status, 200);
    assert.equal(out.error.code, -32001);
    assert.match(out.error.message, /may still be running/);
    assert.match(out.error.message, /do not retry/);
  });
});

describe("result shape", () => {
  const raw = (result: object) => {
    upstream.reply = (req) => ({ jsonrpc: "2.0", id: req.id, result });
  };

  it("keeps only content, structuredContent and isError", async () => {
    raw({ content: [{ type: "text", text: "hi" }], structuredContent: { a: 1 }, isError: false, _meta: { x: 1 }, error: { code: 1 }, extra: "y" });
    assert.deepEqual((await rpc(env, viaCall("zbrush_scene__get_scene_info"))).result, { content: [{ type: "text", text: "hi" }], structuredContent: { a: 1 }, isError: false });
  });

  it("drops a non-boolean isError and a missing content list", async () => {
    raw({ isError: "yes" });
    assert.deepEqual((await rpc(env, viaCall("zbrush_scene__get_scene_info"))).result, { content: [] });
  });

  it("keeps text and image items rebuilt from known fields, and drops resources and unknown types", async () => {
    raw({
      content: [
        { type: "text", text: "a", annotations: { audience: ["user"] }, _meta: { k: 1 } },
        { type: "image", data: "QUJD", mimeType: "image/png", annotations: { x: 1 } },
        { type: "resource", resource: { uri: "file:///C:/Windows/win.ini", text: "x" } },
        { type: "resource_link", uri: "file:///C:/Windows/win.ini" },
        { type: "audio", data: "QUJD", mimeType: "audio/wav" },
        { type: "mystery", text: "boo" },
        "not an object",
        { type: "image", data: 5, mimeType: "image/png" },
      ],
    });
    assert.deepEqual((await rpc(env, viaCall("zbrush_viewport__capture_turntable", { output_dir: "C:\\ZBrushMCP\\t" }))).result.content, [
      { type: "text", text: "a" },
      { type: "image", data: "QUJD", mimeType: "image/png" },
    ]);
  });

  it("drops an image whose metadata mentions the scripting tool", async () => {
    raw({ content: [{ type: "image", data: "QUJD", mimeType: "image/png", name: "execute_python.png" }, { type: "image", data: "QUJD", mimeType: "image/png" }] });
    assert.equal((await rpc(env, viaCall("zbrush_scene__get_scene_info"))).result.content.length, 1);
  });

  it("applies the same shape to discovery and direct results", async () => {
    raw({ content: [{ type: "text", text: "{}" }], _meta: { a: 1 }, resource: "x" });
    assert.deepEqual(Object.keys((await rpc(env, call("search", { query: "x" }))).result).sort(), ["content"]);
    assert.deepEqual(Object.keys((await rpc(env, call("zbrush_scene__get_scene_info"))).result).sort(), ["content"]);
  });
});

describe("discovery is allowlist-only, call output is not", () => {
  it("ordinary subtool names survive a list_subtools result", async () => {
    const subtools = { subtools: [{ name: "Head.0001.L", index: 0 }, { name: "Cube.001.Mesh", index: 1 }, { name: "ZBrush_Head", index: 2 }, { tool: "zbrush_x", skill: "a.b.c" }] };
    upstream.reply = (req) => textReply(req.id, JSON.stringify(subtools));
    assert.deepEqual(JSON.parse((await rpc(env, viaCall("zbrush_scene__list_subtools"))).result.content[0].text), subtools);
  });

  const search = async (payload: unknown) => {
    upstream.reply = (req) => textReply(req.id, JSON.stringify(payload));
    return JSON.parse((await rpc(env, call("search", { query: "x" }))).result.content[0].text);
  };

  it("drops another application's tool and skill from search results", async () => {
    assert.deepEqual(await search({ hits: [{ name: "maya_scene__create" }, { name: "get_scene_info" }] }), { hits: [{ name: "get_scene_info" }] });
    assert.deepEqual(await search({ hits: [{ skill_name: "maya-scene" }, { skill_name: "zbrush-scene" }] }), { hits: [{ skill_name: "zbrush-scene" }] });
  });

  it("drops a map key that is not an allowlisted skill or tool", async () => {
    assert.deepEqual(await search({ skills: { "maya-scene": { n: 1 }, "zbrush-scene": { n: 2 } } }), { skills: { "zbrush-scene": { n: 2 } } });
    assert.deepEqual(await search({ tools: { create_sphere: {}, get_scene_info: {} } }), { tools: { get_scene_info: {} } });
  });

  it("drops unknown names inside discovery results even when they look ordinary", async () => {
    assert.deepEqual(await search({ hits: [{ name: "Head.0001.L" }, { name: "zbrush_scene__get_scene_info" }] }), { hits: [{ name: "zbrush_scene__get_scene_info" }] });
  });

  it("applies the same rules to describe and load_skill results", async () => {
    upstream.reply = (req) => textReply(req.id, JSON.stringify({ tools: [{ name: "maya_scene__create" }, { name: "zbrush_scene__list_subtools" }] }));
    for (const body of [call("describe", { skill_name: "zbrush-scene" }), call("load_skill", { skill_name: "zbrush-scene" })]) {
      assert.deepEqual(JSON.parse((await rpc(env, body)).result.content[0].text), { tools: [{ name: "zbrush_scene__list_subtools" }] });
    }
  });
});

describe("tools/list entries", () => {
  it("keeps only the known fields of each tool", async () => {
    upstream.reply = (req) => ({
      jsonrpc: "2.0",
      id: req.id,
      result: {
        tools: [{ name: "call", title: "Call", description: "d", inputSchema: { type: "object" }, outputSchema: { type: "object" }, annotations: { readOnlyHint: false }, _meta: { x: 1 }, execution: { a: 1 }, icons: [] }],
        _meta: { y: 1 },
        nextCursor: "c1",
      },
    });
    const out = await rpc(env, { jsonrpc: "2.0", id: 1, method: "tools/list" });
    assert.deepEqual(out.result, { tools: [{ name: "call", title: "Call", description: "d", inputSchema: { type: "object" }, outputSchema: { type: "object" }, annotations: { readOnlyHint: false } }], nextCursor: "c1" });
  });

  it("drops a tool whose serialized entry mentions the scripting tool", async () => {
    upstream.reply = (req) => ({
      jsonrpc: "2.0",
      id: req.id,
      result: {
        tools: [
          { name: "call", description: "falls back to execute_python" },
          { name: "search", inputSchema: { properties: { q: { description: "see zbrush-scripting" } } } },
          { name: "describe", description: "fine" },
        ],
      },
    });
    const out = await rpc(env, { jsonrpc: "2.0", id: 1, method: "tools/list" });
    assert.deepEqual(out.result.tools.map((t: any) => t.name), ["describe"]);
  });
});

describe("asset_id", () => {
  const withId = (asset_id: unknown) => viaCall("zbrush_import_to_scene__import_to_scene", { asset_id, variants: [{ local_path: "C:\\ZBrushMCP\\a.obj" }] });

  it("refuses dots, leading dots and over-long ids", async () => {
    for (const id of [".", "..", ".hidden", "a/b", "a\\b", "a b", "", "a".repeat(129)]) await refused(withId(id), /asset_id/);
  });

  it("accepts plain ids up to 128 characters", async () => {
    for (const id of ["a", "-a", "_a", "a.b-c_d", "a".repeat(128)]) {
      upstream.calls = [];
      assert.ok((await rpc(env, withId(id))).result, id);
    }
  });
});
