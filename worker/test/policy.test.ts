// The tool allowlist: what may be called, what is forwarded (and how), what is filtered from replies.

import assert from "node:assert/strict";
import { before, beforeEach, describe, it } from "node:test";
import { LOADABLE_SKILLS, TOOLS } from "../src/allowlist";
import { timeoutMs } from "../src/proxy";
import { ACCESS_ID, ACCESS_SECRET, SECRET_VALUES, UPSTREAM, call, installFakes, makeEnv, mcpPost, quiet, resetAll, rpc, signToken, slug, upstream } from "./helpers";

before(async () => {
  await installFakes();
});
beforeEach(() => resetAll());

const env = makeEnv();
const ok = (id: number, text = "{}") => ({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text }], isError: false } });
const viaCall = (tool: string, args: unknown = {}) => call("call", { tool_slug: slug(tool), arguments: args });

describe("blocked calls never reach the PC", () => {
  const blocked: [string, unknown][] = [
    ["execute_python called directly", call("zbrush_scripting__execute_python", { code: "print(1)" })],
    ["execute_python bare name", call("execute_python", { code: "print(1)" })],
    ["execute_python through call", viaCall("zbrush_scripting__execute_python", { code: "print(1)" })],
    ["execute_python through call with a dotted trick", call("call", { tool_slug: `zbrush.${"ab12cd34"}.x.zbrush_scripting__execute_python` })],
    ["execute_python through the legacy call_tool", call("call_tool", { tool_slug: slug("zbrush_scripting__execute_python") })],
    ["a slug for another application", call("call", { tool_slug: `maya.${"ab12cd34"}.zbrush_scene__get_scene_info` })],
    ["a slug without an instance id", call("call", { tool_slug: "zbrush_scene__get_scene_info" })],
    ["an unknown tool", call("zbrush_scene__delete_everything")],
    ["a prototype-chain name", call("constructor")],
    ["a prototype-chain slug", call("call", { tool_slug: slug("__proto__") })],
    ["describe of execute_python", call("describe", { tool_slug: slug("zbrush_scripting__execute_python") })],
    ["describe of the scripting skill", call("describe", { skill_name: "zbrush-scripting" })],
    ["load_skill of the scripting skill", call("load_skill", { skill_name: "zbrush-scripting" })],
    ["load_skill of an unknown skill", call("load_skill", { skill_name: "evil-skill" })],
    ["load_skill list containing the scripting skill", call("load_skill", { skill_names: ["zbrush-scene", "zbrush-scripting"] })],
    ["load_skill with only a tool group", call("load_skill", { tool_group: "core" })],
    ["lease", call("lease", {})],
    ["bind_instance", call("bind_instance", { instance_id: "x" })],
    ["unbind_instance", call("unbind_instance", {})],
    ["acquire_dcc_instance", call("acquire_dcc_instance", {})],
    ["unload_skill", call("unload_skill", { skill_name: "zbrush-scene" })],
    ["activate_tool_group", call("activate_tool_group", { group_name: "core" })],
    ["list_skills", call("list_skills", {})],
    ["call_tools batch alias", call("call_tools", { calls: [] })],
    ["workflows_run", call("workflows_run", {})],
    ["jobs_cleanup", call("jobs_cleanup", {})],
    ["a job id that is not a UUID", viaCall("jobs_get_status", { job_id: "../../etc" })],
    ["an undeclared argument", viaCall("zbrush_scene__get_scene_info", { code: "x" })],
    ["arguments as a JSON string", call("call", { tool_slug: slug("zbrush_scene__get_scene_info"), arguments: "{\"x\":1}" })],
    ["call with neither slug nor calls", call("call", {})],
    ["call with both slug and calls", call("call", { tool_slug: slug("zbrush_scene__get_scene_info"), calls: [{ tool_slug: slug("zbrush_scene__get_scene_info") }] })],
    ["a batch of more than 25 calls", call("call", { calls: Array.from({ length: 26 }, () => ({ tool_slug: slug("zbrush_scene__get_scene_info") })) })],
    ["an unknown field on a call entry", call("call", { calls: [{ tool_slug: slug("zbrush_scene__get_scene_info"), backend: "x" }] })],
    ["an unknown field on a gateway entry point", call("search", { query: "x", instance_id: "other" })],
    ["a tool name that is not a string", { jsonrpc: "2.0", id: 9, method: "tools/call", params: { name: 5 } }],
  ];
  for (const [label, body] of blocked) {
    it(`refuses ${label}`, async () => {
      const out = await quiet(() => rpc(env, body));
      assert.ok(out.error, JSON.stringify(out));
      assert.equal(out.error.code, -32602);
      assert.equal(upstream.calls.length, 0);
    });
  }

  it("the refusal carries the request id", async () => {
    const out = await quiet(() => rpc(env, { jsonrpc: "2.0", id: "abc", method: "tools/call", params: { name: "execute_python" } }));
    assert.equal(out.id, "abc");
  });
});

describe("methods", () => {
  for (const method of ["resources/list", "resources/read", "resources/subscribe", "prompts/list", "prompts/get", "logging/setLevel", "completion/complete", "sampling/createMessage", "nope"]) {
    it(`${method} is refused and never forwarded`, async () => {
      const out = await quiet(() => rpc(env, { jsonrpc: "2.0", id: 1, method, params: { uri: "file:///C:/Windows/win.ini" } }));
      assert.equal(out.error.code, -32601);
      assert.equal(upstream.calls.length, 0);
    });
  }

  it("ping and the initialized notification are forwarded", async () => {
    await rpc(env, { jsonrpc: "2.0", id: 1, method: "ping" });
    const res = await mcpPost(env, await signToken(), { jsonrpc: "2.0", method: "notifications/initialized" });
    assert.equal(res.status, 202);
    assert.deepEqual(upstream.calls.map((c) => c.body.method), ["ping", "notifications/initialized"]);
  });

  it("other notifications and stray responses are dropped", async () => {
    for (const body of [{ jsonrpc: "2.0", method: "notifications/roots/list_changed" }, { jsonrpc: "2.0", id: 4, result: {} }]) {
      assert.equal((await mcpPost(env, await signToken(), body)).status, 202);
    }
    assert.equal(upstream.calls.length, 0);
  });

  it("initialize offers tools only and drops the PC's resources, prompts and instructions", async () => {
    const out = await rpc(env, { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-06-18", capabilities: { sampling: {} }, clientInfo: { name: "c", version: "1" } } });
    assert.deepEqual(out.result.capabilities, { tools: {} });
    assert.ok(!out.result.instructions.includes("gateway://"));
    assert.deepEqual(upstream.calls[0].body.params.capabilities, {});
  });

  it("malformed JSON is a parse error", async () => {
    const res = await mcpPost(env, await signToken(), "{nope");
    assert.equal(res.status, 400);
    assert.equal(((await res.json()) as any).error.code, -32700);
  });
});

describe("allowed calls", () => {
  it("a typed tool is forwarded through call with the Access headers and nothing else of the caller's", async () => {
    const token = await signToken();
    const res = await mcpPost(env, token, viaCall("zbrush_scene__get_scene_info"), { headers: { Origin: "https://claude.ai", Cookie: "a=b", "Mcp-Protocol-Version": "2026-07-28" } });
    assert.equal(res.status, 200);
    assert.equal(upstream.calls.length, 1);
    const c = upstream.calls[0];
    assert.equal(c.url, `${UPSTREAM}/mcp`);
    assert.equal(c.method, "POST");
    assert.equal(c.headers["cf-access-client-id"], ACCESS_ID);
    assert.equal(c.headers["cf-access-client-secret"], ACCESS_SECRET);
    for (const h of ["authorization", "cookie", "origin", "mcp-protocol-version"]) assert.equal(c.headers[h], undefined, h);
    assert.deepEqual(c.body.params, { name: "call", arguments: { tool_slug: slug("zbrush_scene__get_scene_info"), arguments: {} } });
    const text = JSON.stringify(await res.json());
    for (const s of SECRET_VALUES) assert.ok(!text.includes(s));
  });

  it("every allowlisted tool can be called through its slug", async () => {
    const args: Record<string, unknown> = {
      zbrush_interchange__export_active_subtool_obj: { output_path: "C:\\ZBrushMCP\\a.obj" },
      zbrush_subtool__bake_active_subtool_map: { map_type: "normal", output_path: "C:\\ZBrushMCP\\a.tif" },
      zbrush_brush__create_wrinkle_brush: { output_path: "C:\\ZBrushMCP\\a.ZBP" },
      zbrush_brush__load_wrinkle_brush: { brush_path: "C:\\ZBrushMCP\\a.ZBP" },
      zbrush_viewport__capture_turntable: { output_dir: "C:\\ZBrushMCP\\t", prefix: "t" },
      zbrush_import_to_scene__import_to_scene: { asset_id: "a", variants: [{ local_path: "C:\\ZBrushMCP\\a.obj", format: "obj" }] },
      zbrush_subtool__select_subtool: { index: 1 },
      jobs_get_status: { job_id: "0b6c3a6e-6c1f-4d57-9a43-2f1e0c9d8b7a" },
    };
    for (const tool of Object.keys(TOOLS)) {
      upstream.calls = [];
      const out = await rpc(env, viaCall(tool, args[tool] ?? {}));
      assert.ok(out.result, `${tool}: ${JSON.stringify(out)}`);
      assert.equal(upstream.calls.length, 1, tool);
    }
  });

  it("the allowlist holds no code-execution tool", () => {
    assert.ok(Object.keys(TOOLS).every((t) => !/execute|python|script(?!ing__get_session_info)/.test(t.replace("zbrush_scripting__get_session_info", ""))));
    assert.ok(!LOADABLE_SKILLS.has("zbrush-scripting"));
  });

  it("load_skill works for allowlisted skills only", async () => {
    for (const skill of LOADABLE_SKILLS) {
      upstream.calls = [];
      assert.ok((await rpc(env, call("load_skill", { skill_name: skill, response_format: "toon" }))).result, skill);
      assert.deepEqual(upstream.calls[0].body.params.arguments, { skill_name: skill });
    }
  });

  it("search and describe pass through with output-format switches removed", async () => {
    await rpc(env, call("search", { query: "export", kind: "tool", compact: true, response_format: "toon" }));
    await rpc(env, call("describe", { tool_slug: slug("zbrush_interchange__export_active_subtool_obj") }));
    assert.deepEqual(upstream.calls[0].body.params.arguments, { query: "export", kind: "tool" });
    assert.equal(upstream.calls.length, 2);
  });

  it("only meta.dcc.async survives on a call", async () => {
    await rpc(env, call("call", { tool_slug: slug("zbrush_subtool__remesh_active_subtool"), meta: { dcc: { async: true, wait_for_terminal: true }, lease_owner: "x" } }));
    assert.deepEqual(upstream.calls[0].body.params.arguments.meta, { dcc: { async: true } });
    const bad = await quiet(() => rpc(env, call("call", { tool_slug: slug("zbrush_scene__get_scene_info"), meta: { dcc: { async: "yes" } } })));
    assert.equal(bad.error.code, -32602);
  });

  it("a batch of allowed calls is forwarded as one call", async () => {
    await rpc(env, call("call", { calls: [{ tool_slug: slug("zbrush_scene__get_scene_info") }, { tool_slug: slug("zbrush_scene__list_subtools"), arguments: {} }], stop_on_error: true }));
    assert.equal(upstream.calls.length, 1);
    assert.equal(upstream.calls[0].body.params.arguments.calls.length, 2);
    assert.equal(upstream.calls[0].body.params.arguments.stop_on_error, true);
  });

  it("the session id is passed both ways", async () => {
    const res = await mcpPost(env, await signToken(), viaCall("zbrush_scene__get_scene_info"), { headers: { "Mcp-Session-Id": "gw-abc" } });
    assert.equal(upstream.calls[0].headers["mcp-session-id"], "gw-abc");
    assert.equal(res.headers.get("Mcp-Session-Id"), "gw-session-1");
    await mcpPost(env, await signToken(), viaCall("zbrush_scene__get_scene_info"), { headers: { "Mcp-Session-Id": "bad value\r\n" } });
    assert.equal(upstream.calls[1].headers["mcp-session-id"], undefined);
  });
});

describe("tools/list", () => {
  it("keeps only the gateway entry points and allowlisted tools", async () => {
    const out = await rpc(env, { jsonrpc: "2.0", id: 1, method: "tools/list" });
    assert.deepEqual(out.result.tools.map((t: any) => t.name), ["search", "describe", "load_skill", "call", "zbrush_scene__get_scene_info"]);
  });
});

describe("batches", () => {
  it("a batch with one blocked call answers that one with an error and forwards the rest", async () => {
    const batch = [viaCall("zbrush_scene__get_scene_info"), call("zbrush_scripting__execute_python", { code: "x" }), { jsonrpc: "2.0", id: 77, method: "tools/list" }];
    const res = await quiet(async () => mcpPost(env, await signToken(), batch));
    const out = (await res.json()) as any[];
    assert.equal(upstream.calls.length, 1);
    assert.deepEqual(upstream.calls[0].body.map((m: any) => m.id), [batch[0].id, 77]);
    const blockedReply = out.find((r) => r.id === batch[1].id);
    assert.equal(blockedReply.error.code, -32602);
    assert.ok(out.find((r) => r.id === batch[0].id).result);
    const list = out.find((r) => r.id === 77);
    assert.ok(!list.result.tools.some((t: any) => t.name.includes("execute_python")));
  });

  it("a batch of only blocked calls never contacts the PC", async () => {
    const res = await quiet(async () => mcpPost(env, await signToken(), [call("execute_python"), call("lease")]));
    assert.equal(((await res.json()) as any[]).length, 2);
    assert.equal(upstream.calls.length, 0);
  });

  it("an empty batch is refused", async () => {
    assert.equal((await quiet(async () => mcpPost(env, await signToken(), []))).status, 400);
  });
});

describe("discovery results", () => {
  const hits = JSON.stringify({
    hits: [
      { tool_slug: slug("zbrush_scripting__execute_python") },
      { tool_slug: slug("zbrush_scene__get_scene_info") },
      { tool_slug: "maya.ffff0000.create_sphere" },
      { skill_name: "zbrush-scripting" },
      { skill_name: "zbrush-subtool" },
    ],
  });

  it("search results lose everything that is not allowlisted", async () => {
    upstream.reply = (req) => ok(req.id, hits);
    const out = await rpc(env, call("search", { query: "python" }));
    const body = JSON.parse(out.result.content[0].text);
    assert.deepEqual(body.hits, [{ tool_slug: slug("zbrush_scene__get_scene_info") }, { skill_name: "zbrush-subtool" }]);
  });

  it("a result that is not JSON is withheld", async () => {
    upstream.reply = (req) => ok(req.id, "execute_python is at zbrush.ab12cd34.zbrush_scripting__execute_python");
    const out = await rpc(env, call("search", { query: "python" }));
    assert.ok(!out.result.content[0].text.includes("execute_python"));
  });

  it("a tool's own output keeps ordinary names and is withheld when it mentions the scripting tool", async () => {
    const subtools = { subtools: [{ name: "Head.0001.L" }, { name: "Cube.001.Mesh" }, { name: "ZBrush_Head" }] };
    upstream.reply = (req) => ok(req.id, JSON.stringify(subtools));
    assert.deepEqual(JSON.parse((await rpc(env, viaCall("zbrush_scene__list_subtools"))).result.content[0].text), subtools);
    upstream.reply = (req) => ok(req.id, JSON.stringify({ subtools: [{ name: "execute_python" }] }));
    assert.match((await rpc(env, viaCall("zbrush_scene__list_subtools"))).result.content[0].text, /Result withheld/);
  });
});

describe("limits and upstream failures", () => {
  it("a body over MAX_BODY_BYTES is refused with 413", async () => {
    const small = makeEnv({ MAX_BODY_BYTES: "2048" });
    const res = await quiet(async () => mcpPost(small, await signToken(), call("search", { query: "x".repeat(4000) })));
    assert.equal(res.status, 413);
    assert.equal(upstream.calls.length, 0);
  });

  it("a timeout says the operation may still be running", async () => {
    upstream.behaviour = "hang";
    const fast = makeEnv({ UPSTREAM_TIMEOUT_MS: "1000" });
    const started = Date.now();
    const res = await quiet(async () => mcpPost(fast, await signToken(), viaCall("zbrush_subtool__remesh_active_subtool")));
    assert.ok(Date.now() - started < 4000);
    const out = (await res.json()) as any;
    assert.equal(res.status, 200);
    assert.equal(out.error.code, -32001);
    assert.match(out.error.message, /may still be running/);
    assert.match(out.error.message, /do not retry/);
  });

  it("the timeout defaults to 95 seconds and is capped at 99 seconds", () => {
    const t = (v: string | undefined) => timeoutMs({ UPSTREAM_TIMEOUT_MS: v });
    assert.equal(t(undefined), 95000);
    assert.equal(t("60000"), 60000);
    assert.equal(t("120000"), 99000);
    assert.equal(t("99999999"), 99000);
    assert.equal(t("5"), 95000);
    assert.equal(t("abc"), 95000);
  });

  it("an unreachable PC gives a generic message", async () => {
    upstream.behaviour = "down";
    const res = await quiet(async () => mcpPost(env, await signToken(), viaCall("zbrush_scene__get_scene_info")));
    assert.equal(res.status, 502);
    const text = JSON.stringify(await res.json());
    assert.match(text, /could not be reached/);
    for (const s of [...SECRET_VALUES, UPSTREAM, "simulated"]) assert.ok(!text.includes(s), s);
  });

  it("a redirect (an Access login page) and a non-JSON reply are not followed or relayed", async () => {
    for (const behaviour of ["redirect", "html"] as const) {
      upstream.behaviour = behaviour;
      const res = await quiet(async () => mcpPost(env, await signToken(), viaCall("zbrush_scene__get_scene_info")));
      assert.equal(res.status, 502, behaviour);
      assert.ok(!JSON.stringify(await res.json()).includes("login.example.test"));
    }
  });

  it("without the Access token nothing is sent", async () => {
    const res = await quiet(async () => mcpPost(makeEnv({ CF_ACCESS_CLIENT_SECRET: undefined }), await signToken(), viaCall("zbrush_scene__get_scene_info")));
    assert.equal(res.status, 503);
    assert.equal(upstream.calls.length, 0);
  });

  it("an upstream origin that is not a bare https origin is refused", async () => {
    for (const origin of ["http://mary.example.test", "https://mary.example.test/admin", "https://user:pw@mary.example.test", "nonsense"]) {
      const res = await quiet(async () => mcpPost(makeEnv({ UPSTREAM_ORIGIN: origin }), await signToken(), viaCall("zbrush_scene__get_scene_info")));
      assert.equal(res.status, 503, origin);
    }
    assert.equal(upstream.calls.length, 0);
  });
});
