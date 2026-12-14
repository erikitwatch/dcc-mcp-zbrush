# 1. Fork dcc-mcp-zbrush for Mary's ZBrush MCP (Dec 2026)

Decided (Erik, Dec 13–14, 2026): Mary's ZBrush MCP is built on `dcc-mcp/dcc-mcp-zbrush`, kept as the fork
`erikitwatch/dcc-mcp-zbrush`. It serves one person's PC (Mary, machine MurryPC).

- **Why this one:** it is actively maintained, has tests and CI, and its tools fit the real limits of the ZBrush
  Python SDK.
- **Rejected:** `newsbubbles/zbrush-mcp` (one untested commit, and an issue reports ZBrush freezing) and the DCCMCP
  Sculpting Server (its packages are not published).
- **Keep the fork mergeable with upstream.** Fork-owned files live beside upstream's (`docs/fork/`, `scripts/fork/`,
  `worker/`); upstream-owned files change as little as possible. Fixes that upstream would want may be offered back
  later, but only with Erik's OK.
