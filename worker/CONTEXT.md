# worker/: the remote MCP server for one person's ZBrush

Cloudflare Worker `mary-zbrush-mcp`. It publishes ZBrush as an MCP server at `https://mcp.wmtech.app/mary/zbrush` and relays to the dcc-mcp sidecar on her PC.

## What it is

An OAuth-protected MCP proxy with a default-deny tool allowlist. It never runs tools itself and stores nothing (no KV, no D1). The shell (Duo SSO, source-IP gate, email allow-list) follows `erikitwatch/ninja-mcp`.

## Reads

- `src/index.ts`, `src/proxy.ts`, `src/policy.ts`, `src/allowlist.ts`, `src/paths.ts`: the request flow and the rules.
- `src/duo-auth.ts`, `src/ip-allow.ts`: copied from ninja-mcp; change them there first.
- `wrangler.jsonc`: routes and vars `ALLOWED_EMAILS`, `ALLOWED_CIDRS`, `MCP_PATH`, `UPSTREAM_ORIGIN`, `ALLOWED_PATH_ROOT`, `UPSTREAM_TIMEOUT_MS` (default 95000, capped at 99000), `MAX_BODY_BYTES`, `MAX_REPLY_BYTES`.
- Secrets, by name only: `DUO_SSO_ISSUER`, `DUO_SSO_CLIENT_ID`, `DUO_SSO_CLIENT_SECRET`, `CF_ACCESS_CLIENT_ID`, `CF_ACCESS_CLIENT_SECRET`.
- Upstream origin `https://mary-zbrush.wmtech.app`: a Cloudflare Tunnel to `http://127.0.0.1:9765`, the dcc-mcp gateway.

## Does

1. IP gate, then Duo OAuth bearer check, then email allow-list. No token gets 401 with `resource_metadata`.
2. Screens every JSON-RPC message, batches included (a repeated id refuses the batch): allowlisted gateway entry points and tools only, `execute_python`, the dialog tools and any skill load outside the allowlist refused, every argument type-checked, every path argument present and confined to `ALLOWED_PATH_ROOT`.
3. Rebuilds the request and adds the `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers.
4. Sends it through the tunnel to `/mcp` only, waits at most `UPSTREAM_TIMEOUT_MS`, and filters every reply, rebuilt from `content` (text and image items), `structuredContent` and `isError` only: discovery results and tool lists keep only exactly allowlisted tool and skill names, a backend tool's own output is left alone, anything still mentioning `execute_python` or the scripting skill is withheld, upstream errors are reduced to a code and a generic message, and replies over `MAX_REPLY_BYTES` are refused.

## Writes/serves

- `mcp.wmtech.app/mary/zbrush*` and `mcp.wmtech.app/.well-known/oauth-protected-resource/mary/zbrush*`, set in `wrangler.jsonc`.
- `/mary/zbrush/health`, open, answers only `{ok, service}`: no configuration state, path root, limits or counts.
- The PC side is set up by [`../docs/mary-pc-setup.md`](../docs/mary-pc-setup.md).

## Check

- `npm test`
- `npx tsc --noEmit` (or `npm run typecheck` to cover tests too)
- `npx wrangler deploy --dry-run`

Deploy is manual (`npm run deploy`) after review; no CI deploys this folder.

## Where the rules live

- Allowlist (tools, skills, arguments, slug format): [`src/allowlist.ts`](src/allowlist.ts)
- Message screening and reply filtering: [`src/policy.ts`](src/policy.ts)
- Path-root logic: [`src/paths.ts`](src/paths.ts)
- Upstream call, timeout, error text: [`src/proxy.ts`](src/proxy.ts)
- Tests that pin them: `test/policy.test.ts`, `test/review.test.ts`, `test/paths.test.ts`, `test/smoke.test.ts`
