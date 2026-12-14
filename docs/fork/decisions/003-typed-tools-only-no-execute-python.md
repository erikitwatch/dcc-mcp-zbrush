# 3. The Worker forwards typed tools only; no execute_python (Dec 2026)

Decided (Erik, Dec 13–14, 2026): the Worker forwards only the typed ZBrush tools, default deny. `execute_python` and
anything that loads the scripting skill are blocked. File-path arguments are confined to `C:\ZBrushMCP\`.

- **Why:** a public URL plus run-any-code would be remote code execution on Mary's PC.
- **Future:** Erik-approved custom Python scripts may be added as named typed tools, each through its own decision.
