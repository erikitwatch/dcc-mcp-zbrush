// HTTP shell: health, IP gate, 401 + WWW-Authenticate, protected-resource metadata, Duo token checks and the email allow-list.

import assert from "node:assert/strict";
import { before, beforeEach, describe, it } from "node:test";
import { BROWSER_IP, CLAUDE_IP, HOST, MCP_PATH, OUTSIDER, SECRET_VALUES, get, installFakes, makeEnv, mcpPost, quiet, resetAll, send, signToken, upstream } from "./helpers";

before(async () => {
  await installFakes();
});
beforeEach(() => resetAll());

const list = { jsonrpc: "2.0", id: 1, method: "tools/list" };

describe("HTTP shell", () => {
  const env = makeEnv();

  it("health answers 200 from anywhere and leaks no secrets", async () => {
    for (const p of [`${MCP_PATH}/health`, "/health", "/"]) {
      const res = await get(env, p, BROWSER_IP);
      assert.equal(res.status, 200, p);
      const text = await res.text();
      const body = JSON.parse(text);
      assert.equal(body.ok, true);
      assert.deepEqual(Object.keys(body).sort(), ["allow_list", "introspectionConfigured", "ip_allowlist", "issuerConfigured", "mcp", "ok", "service"]);
      for (const s of SECRET_VALUES) assert.ok(!text.includes(s), "secret in health output");
    }
  });

  it("health does not reveal the folder, the upstream, limits or tool counts", async () => {
    const text = await (await get(env, "/health", BROWSER_IP)).text();
    for (const word of ["ZBrushMCP", "upstream", "path_root", "tools", "skills", "timeout", "mary-zbrush", "example.test"]) assert.ok(!text.toLowerCase().includes(word.toLowerCase()), word);
  });

  it("the MCP endpoint and discovery documents answer 403 from outside the allowed range", async () => {
    const res = await quiet(() => mcpPost(env, null, list, { ip: BROWSER_IP }));
    assert.equal(res.status, 403);
    for (const p of [`/.well-known/oauth-protected-resource${MCP_PATH}`, "/.well-known/oauth-protected-resource"]) {
      assert.equal((await quiet(() => get(env, p, BROWSER_IP))).status, 403, p);
    }
    assert.equal(upstream.calls.length, 0);
  });

  it("an unauthenticated request gets 401 with the resource-metadata header and never reaches the PC", async () => {
    const res = await mcpPost(env, null, list);
    assert.equal(res.status, 401);
    const h = res.headers.get("WWW-Authenticate") ?? "";
    assert.match(h, new RegExp(`resource_metadata="https://${HOST}/\\.well-known/oauth-protected-resource${MCP_PATH}"`));
    assert.equal(upstream.calls.length, 0);
  });

  it("protected-resource metadata names the Duo issuer and offline_access", async () => {
    const res = await get(env, `/.well-known/oauth-protected-resource${MCP_PATH}`, CLAUDE_IP);
    assert.equal(res.status, 200);
    const body = (await res.json()) as any;
    assert.equal(body.resource, `https://${HOST}${MCP_PATH}`);
    assert.deepEqual(body.authorization_servers, ["https://sso-test.sso.duosecurity.test/oidc/DIEXAMPLE0000"]);
    assert.ok(body.scopes_supported.includes("offline_access"));
  });

  it("other paths are refused or unknown", async () => {
    assert.equal((await send(env, new Request(`https://${HOST}${MCP_PATH}/admin`, { headers: { "CF-Connecting-IP": CLAUDE_IP } }))).status, 404);
    assert.equal((await get(env, "/elsewhere", CLAUDE_IP)).status, 404);
  });
});

describe("authentication", () => {
  const env = makeEnv();
  const status = async (token: string) => (await quiet(() => mcpPost(env, token, list))).status;

  it("accepts a valid token", async () => assert.equal(await status(await signToken()), 200));
  it("rejects a token for another resource", async () => assert.equal(await status(await signToken({ aud: "https://mcp.wmtech.app/wit/ninja" })), 401));
  it("rejects a token from another issuer", async () => assert.equal(await status(await signToken({ iss: "https://evil.test/oidc/X" })), 401));
  it("rejects an expired token", async () => assert.equal(await status(await signToken({ expInSeconds: -10 })), 401));
  it("rejects garbage", async () => assert.equal(await status("not.a.jwt"), 401));

  it("someone not on the allow list gets 403 and nothing reaches the PC", async () => {
    const res = await quiet(async () => mcpPost(env, await signToken({ email: OUTSIDER }), list));
    assert.equal(res.status, 403);
    assert.equal(upstream.calls.length, 0);
  });

  it("an empty ALLOWED_EMAILS lets nobody in (fail closed)", async () => {
    for (const v of ["", " , ", undefined]) {
      const res = await quiet(async () => mcpPost(makeEnv({ ALLOWED_EMAILS: v }), await signToken(), list));
      assert.equal(res.status, 403, `ALLOWED_EMAILS=${v}`);
    }
    assert.equal(upstream.calls.length, 0);
  });

  it("a token without an email is refused", async () => {
    assert.equal((await quiet(async () => mcpPost(env, await signToken({ email: null }), list))).status, 403);
  });

  it("allow-list matching ignores case", async () => {
    assert.equal(await status(await signToken({ email: "ERIK@TheSolutionTailor.com" })), 200);
  });

  it("GET and DELETE are not offered", async () => {
    const token = await signToken();
    for (const method of ["GET", "DELETE"]) {
      const res = await send(env, new Request(`https://${HOST}${MCP_PATH}`, { method, headers: { Authorization: `Bearer ${token}`, "CF-Connecting-IP": CLAUDE_IP } }));
      assert.equal(res.status, 405, method);
    }
    assert.equal(upstream.calls.length, 0);
  });
});
