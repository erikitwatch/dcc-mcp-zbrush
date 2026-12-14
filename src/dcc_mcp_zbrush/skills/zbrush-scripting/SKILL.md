---
name: zbrush-scripting
description: >-
  Thin-harness skill — session diagnostics for ZBrush 2026.1+. Use to verify MCP
  wiring and read version and subtool counts. Arbitrary Python execution is not
  part of this skill.
license: MIT
compatibility: "dcc-mcp-zbrush 0.2+, ZBrush 2026.1+, dcc-mcp-core 0.22.2+"
allowed-tools: Bash Read Write Edit
metadata:
  dcc-mcp:
    dcc: zbrush
    layer: thin-harness
    stage: bootstrap
    version: "1.0.0"
    tags: [zbrush, diagnostics, bootstrap]
    search-hint: "session info, version, health check"
    tools: tools.yaml
---

# zbrush-scripting

Bootstrap diagnostics. Call typed tools from `zbrush-scene`, `zbrush-subtool`, or
`zbrush-interchange` for everything else.

## When to use

- Verify MCP connectivity → `get_session_info`

## Safety

- All tools use `affinity: main` because ZBrush APIs are host-bound.
- `execute_python` lives in the opt-in `zbrush-execute-python` skill, which is
  not discovered unless `DCC_MCP_ZBRUSH_ALLOW_EXECUTE_PYTHON=1`.
