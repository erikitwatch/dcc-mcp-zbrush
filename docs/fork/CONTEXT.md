# docs/fork/CONTEXT.md: catalog of the fork's documents and the upstream docs it sits beside

The catalog. It points and holds no content; open only the document your task needs.

## Fork-owned

| Document                                  | Role                    | Open it when                                                         |
| ----------------------------------------- | ----------------------- | -------------------------------------------------------------------- |
| [handoff.md](handoff.md)                  | status                  | starting, or asked where things stand, what's next, what waits on Erik |
| [log/2026-12-14.md](log/2026-12-14.md)    | record                  | asking what happened when                                            |
| [decisions.md](decisions.md)              | rules (settled choices) | the generated index of `decisions/`, one file each                   |
| [decisions/](decisions/001-fork-dcc-mcp-zbrush-for-marys-zbrush-mcp.md) | rules | reading or reversing a choice: why this fork, the tunnel, typed tools only |

Added by the Worker PR: `worker/CONTEXT.md` (the Cloudflare Worker) and `docs/mary-pc-setup.md` (setting up MurryPC).

## Upstream-owned (kept as upstream has them)

| Document                                         | What it is                                                              |
| ------------------------------------------------ | ----------------------------------------------------------------------- |
| [../../README.md](../../README.md)               | upstream's overview and agent workflow                                  |
| [../../install.md](../../install.md)             | the canonical install SOP                                               |
| [../install.md](../install.md)                   | a pointer to the root `install.md`                                      |
| [../development.md](../development.md)          | contributor setup, running from source, plugin packaging                |
| [../blocked-bridge.md](../blocked-bridge.md)     | the safeguards for a blocked ZBrush bridge                              |
| [../goz-snapshot.md](../goz-snapshot.md)         | the read-only GoZ snapshot candidate (schema v1)                        |
| [../PRD.md](../PRD.md)                           | upstream's product requirements                                         |
| [../agent-docs.yaml](../agent-docs.yaml)         | upstream's source for its `AGENTS.md` and `llms.txt` (see the hard rules in `AGENTS.md`) |
| [../../llms.txt](../../llms.txt)                 | upstream's minimal agent entry, left as is                              |
| [../../CHANGELOG.md](../../CHANGELOG.md)         | upstream's release notes                                                |
