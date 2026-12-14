---
name: zbrush-execute-python
description: >-
  Opt-in escape hatch — controlled Python execution inside ZBrush 2026.1+. Only
  discovered when DCC_MCP_ZBRUSH_ALLOW_EXECUTE_PYTHON=1. Not for routine scene
  edits — prefer zbrush-scene or domain skills first.
license: MIT
compatibility: "dcc-mcp-zbrush 0.2+, ZBrush 2026.1+, dcc-mcp-core 0.22.2+"
allowed-tools: Bash Read Write Edit
metadata:
  dcc-mcp:
    dcc: zbrush
    layer: thin-harness
    stage: bootstrap
    version: "1.0.0"
    tags: [zbrush, scripting, python, automation]
    search-hint: "execute python, run script, zbrush.commands"
    tools: tools.yaml
---

# zbrush-execute-python

Disabled by default. Set `DCC_MCP_ZBRUSH_ALLOW_EXECUTE_PYTHON=1` before starting
the sidecar to make this skill discoverable and loadable.

## When to use

- One-off SDK experiment with no typed tool yet → `execute_python`

## Safety

- `affinity: main` because ZBrush APIs are host-bound.
- `execute_python` is destructive and non-idempotent by default.
- The tool also refuses to run when the opt-in variable is unset.
