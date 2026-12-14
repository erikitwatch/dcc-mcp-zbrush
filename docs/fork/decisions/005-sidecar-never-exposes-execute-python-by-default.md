# 5. The sidecar never exposes execute_python by default (Dec 2026)

Decided (Erik, Dec 14, 2026): typed tools only; approved Python scripts later. The sidecar does not offer
`execute_python` unless the operator turns it on, so the Worker's allow list (decision 3) is not the only thing
standing between a caller and run-any-code.

- **What changed:** `execute_python` moved out of `zbrush-scripting` into `zbrush-execute-python`, kept in
  `src/dcc_mcp_zbrush/optin_skills/`. That folder is a skill search path, and `load_skill` accepts the skill, only
  when `DCC_MCP_ZBRUSH_ALLOW_EXECUTE_PYTHON=1`. The tool also refuses to run without it. Minimal mode is `zbrush-scene`
  plus `get_session_info`.
- **Why:** defence in depth. A Worker bug or a mistyped allow list must not turn a public URL into code execution on
  Mary's PC.
- **Not covered:** the plugin's raw socket handler still accepts an `execute_python` request. It listens on loopback
  only and the sidecar never sends one without the opt-in.
- **Future:** an Erik-approved script becomes its own named typed tool, through its own decision.
