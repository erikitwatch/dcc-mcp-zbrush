# AGENTS.md — dcc-mcp-zbrush (Erik's fork): entry file for every agent

This is the entry file (ICM, [decision 4](docs/fork/decisions/004-the-fork-is-organized-for-agents-by-icm.md)).
`CLAUDE.md` only points here. It runs past ICM's ~60 lines because the upstream agent notes must stay below,
unchanged, so merges from upstream stay easy. Everything above that section is the fork's.

## This fork

`erikitwatch/dcc-mcp-zbrush` is Erik's fork of `dcc-mcp/dcc-mcp-zbrush` (maintainer loonghao): a Python package plus
a ZBrush plugin that plugs ZBrush into the DCC-MCP gateway. The fork serves one person's PC (Mary, machine MurryPC)
and puts it behind a remote MCP at `https://mcp.wmtech.app/mary/zbrush` (decisions 1 to 3). Keep it mergeable with
`upstream/main`: the fork's own files live in the places listed below, and upstream-owned files change as little
as possible.

## Where things live

| Path                                                                | What it holds                                                                          |
| ------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| `AGENTS.md`, `CLAUDE.md`                                            | this entry file, and the one line `@AGENTS.md`                                         |
| `docs/fork/`                                                        | everything the fork owns: catalog, handoff, log, decisions ([CONTEXT.md](docs/fork/CONTEXT.md)) |
| `scripts/check-icm-updated.sh`, `scripts/fork/`, `_tools/`          | the ICM check, the decisions index generator, the link checker                         |
| `.github/workflows/fork-icm.yml`                                    | CI for the two checks above; the other workflows are upstream's                        |
| `worker/` (added by the Worker PR)                                  | the Cloudflare Worker `mary-zbrush-mcp`, with its own `worker/CONTEXT.md`              |
| `docs/mary-pc-setup.md` (added by the Worker PR)                    | setting up MurryPC: sidecar and tunnel connector                                       |
| `src/`, `bridge/`, `tests/`, `tools/`, `README.md`, `install.md`, `llms.txt`, upstream `docs/*.md` | upstream's: the package, the ZBrush plugin and their docs; keep edits minimal |

## Route by task

| If you are                                       | Read first                                                                                              |
| ------------------------------------------------ | ------------------------------------------------------------------------------------------------------- |
| starting, or asked for status                    | [docs/fork/handoff.md](docs/fork/handoff.md): where things stand, what's next, what waits on Erik       |
| asking what happened when                        | [docs/fork/log/](docs/fork/log/2026-12-14.md), newest date first                                        |
| about to reverse or add a settled choice         | [docs/fork/decisions.md](docs/fork/decisions.md), the index; then that one file in `docs/fork/decisions/` |
| looking for a fork document                      | [docs/fork/CONTEXT.md](docs/fork/CONTEXT.md): the catalog, fork and upstream docs, one line each        |
| working on the Worker                            | `worker/CONTEXT.md` (added by the Worker PR); decisions 2 and 3 first                                   |
| setting up or fixing MurryPC                     | `docs/mary-pc-setup.md` (added by the Worker PR)                                                        |
| changing the ZBrush tools, skills or bridge      | the upstream notes below, [docs/development.md](docs/development.md), [docs/blocked-bridge.md](docs/blocked-bridge.md) |
| installing the adapter                           | [install.md](install.md), the canonical install SOP                                                     |

## Hard rules

- **No secrets in the repo, a PR, a log or chat.** Tunnel tokens, the Access service token `mary-zbrush-worker` and
  Worker secrets are stored only as Worker secrets or on MurryPC (decision 2).
- **Typed tools only, remotely.** Nothing that runs arbitrary code is forwarded to the Worker's caller: no
  `execute_python`, nothing that loads the scripting skill; file paths stay in `C:\ZBrushMCP\` (decision 3). The
  sidecar itself leaves `execute_python` out unless `DCC_MCP_ZBRUSH_ALLOW_EXECUTE_PYTHON=1` (decision 5).
- **Change through a branch and a pull request;** never push to `main`. Erik merges himself any PR that changes
  `CLAUDE.md`, anything under `.github/`, `wrangler.jsonc` or `wrangler.toml`, migrations, or upstream's agent docs
  (`llms.txt`, `docs/agent-docs.yaml`, the upstream section of this file), and any PR that is a draft or titled `[test]`.
- **Keep upstream mergeable.** Don't reformat, rename or move upstream files; add fork files beside them. Offer a fix
  back to `dcc-mcp/dcc-mcp-zbrush` only with Erik's OK (decision 1). Don't run `tools/sync_agent_docs.py`: it
  rewrites this file from `docs/agent-docs.yaml` and drops this section.
- **Decisions are one file each in `docs/fork/decisions/`.** Take the next free number (the highest in
  [docs/fork/decisions.md](docs/fork/decisions.md) plus one); 006 and up are open. Rebuild the index with
  `python scripts/fork/decisions_index.py`.

## Keeping ICM current (a hard rule)

Every pull request updates, in the same pull request, each ICM file its change makes stale: `docs/fork/handoff.md`
and the dated log in `docs/fork/log/`, a decision file for a settled choice, `docs/fork/CONTEXT.md` for a new fork
document, `worker/CONTEXT.md` for Worker changes, `docs/mary-pc-setup.md` for MurryPC changes, and this file for a
new rule or path. Findings and open questions go into the repo (counts and outcomes only), never only into chat.
CI (`.github/workflows/fork-icm.yml`) runs `bash scripts/check-icm-updated.sh`: a PR that changes `src/`, `bridge/`,
`worker/` or `scripts/` and no ICM file fails, unless its body has a line `ICM: unchanged - <reason>` (three words
or more; after adding it, re-run the check). Locally: `BASE=origin/main bash scripts/check-icm-updated.sh` and
`python -I _tools/links.py --only AGENTS.md --only docs/fork --only worker/CONTEXT.md`.

## Upstream agent notes (from dcc-mcp/dcc-mcp-zbrush)

# AGENTS.md — dcc-mcp-zbrush

> Navigation map for AI agents. Detailed API lives in `README.md`.

## Agent Control Path

AI agent runtimes use the `dcc-mcp` skill and `dccmcp` commands
(`dcc-mcp-cli` remains a compatibility alias). The default local profile may
call an instance directly; gateway routing is available:

```bash
dccmcp search --query "<task>" --dcc-type zbrush
# Follow the returned next_step before calling the selected tool.
dccmcp call <tool-slug> --json '{"key":"value"}'
```

Use `dccmcp list` for live instances and `dccmcp dcc-types` for
release-catalog support. IDE users may continue to configure the gateway MCP
endpoint; adapter-local Python start APIs are for host bootstrap and tests.
For task evidence in gateway statistics, route calls with
`--require-gateway --agent-session-id <task-id>`; direct local MCP calls are
not included in those statistics.

### CLI availability and updates

If `dccmcp` is missing, obtain user consent before using the official
install commands in the README Agent workflow. Keep an official build current
with:

```bash
dccmcp update check
dccmcp update
```

`update` checks, downloads, and stages the latest CLI for the next launch; it does not replace
a running server.

## Quick facts

- **Target host:** ZBrush **2026.1+** with embedded Python SDK (`zbrush.commands (embedded Python SDK)`)
- **CLI default:** sidecar (`dcc-mcp-zbrush --mode sidecar`) via `bridge/plugin/mcp_socket_bridge.py`
- **Plugin default:** sidecar main-thread bridge inside ZBrush
- **Library auto-detect:** `resolve_mode()` detects ZBrush availability; falls back to sidecar
- **Do not assume:** ZBrush HTTP REST API — it does not exist in official docs
- **Do not assume:** Rust: only via dcc-mcp-core wheel; no Rust plugin inside ZBrush
- **Do not assume:** dcc-mcp-core _core.pyd is safe to import into the ZBrush embedded VM

## Skills-first workflow

```
search_skills(query="subtool") → find skill
load_skill("zbrush-scene") → expand tools
call zbrush_scene__list_subtools
execute_python is off by default; DCC_MCP_ZBRUSH_ALLOW_EXECUTE_PYTHON=1 enables zbrush-execute-python
```

Default minimal mode loads zbrush-scripting, zbrush-scene.

## Key files

|Path|Role|
|---|---|
|src/dcc_mcp_zbrush/server.py|ZBrushMcpServer composition root|
|src/dcc_mcp_zbrush/_executor.py|In-process dispatcher for embedded VM|
|src/dcc_mcp_zbrush/bridge.py|Sidecar socket bridge client|
|bridge/plugin/mcp_socket_bridge.py|In-ZBrush main-thread TCP bridge imported by a bounded managed init.py block|
|bridge/plugin/dcc_mcp_zbrush/__init__.py|Auto-start embedded server|

## ZBrush Python VM constraints

- Persistent interpreter shared across scripts
- subprocess / multiprocessing invoking sys.executable are unsupported
- Python background threads do not run reliably after a startup script returns
- All zbrush.commands calls must run on the host main thread
- The socket bridge must pump zbc.update while polling with a short timeout
- Scene APIs must use affinity: main

## Agent entry points

|File|Role|
|---|---|
|llms.txt|Minimal agent entry (modes, install, health check, failure modes)|

## External docs

- ZBrush Python SDK: https://developers.maxon.net/docs/zbrush/py/2026_1_0/index.html
- Upstream core llms.txt: https://github.com/dcc-mcp/dcc-mcp-core/blob/main/llms.txt
- Canonical install SOP: https://raw.githubusercontent.com/dcc-mcp/dcc-mcp-zbrush/main/install.md
