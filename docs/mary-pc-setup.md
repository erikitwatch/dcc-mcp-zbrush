# mary-pc-setup.md: set up this fork's ZBrush sidecar and tunnel on the PC

Steps for the Windows PC that runs ZBrush 2026.1 or newer, so the remote MCP server in [`worker/`](../worker/CONTEXT.md) can reach it. Run them in PowerShell as the PC's own user unless a step says admin. The upstream install procedure is in [`install.md`](../install.md); this page replaces its source (this fork, not upstream's PyPI release) and adds the service, tunnel and folder steps. `<tag>` is a release tag of this fork (`erikitwatch/dcc-mcp-zbrush`) given to you by the person who runs the remote server; `<version>` is the version in that tag's `pyproject.toml`.

1. Check the installed ZBrush version first. Run
   `(Get-Item "C:\Program Files\Maxon ZBrush 2026\ZBrush.exe").VersionInfo.ProductVersion`
   (adjust the path to the real install). Upstream issues #83 and #106 report install and verify failing on ZBrush 2026.2.1 and 2027. If the version is one of those, stop here and tell the person who runs the remote server before installing.

2. Install the sidecar from the fork, pinned to the commit the tag points at (needs Git and Python 3.10 or newer). Do not use `pip install dcc-mcp-zbrush`: that is upstream's release and would not carry this fork's fixes. Find the commit SHA for the tag first; for an annotated tag use the line ending in `^{}`, for a lightweight tag the only line:
   ```
   git ls-remote https://github.com/erikitwatch/dcc-mcp-zbrush "refs/tags/<tag>" "refs/tags/<tag>^{}"
   python -m pip install "git+https://github.com/erikitwatch/dcc-mcp-zbrush@<commit sha>"
   ```
   pip puts `dcc-mcp-zbrush.exe` in its Scripts folder, which is usually not on PATH. Print it and keep it for the next steps:
   `python -c "import sysconfig; print(sysconfig.get_path('scripts'))"` (below, `<scripts>` stands for that folder).

3. Create the only folder the remote server may read or write:
   `New-Item -ItemType Directory -Force C:\ZBrushMCP`

4. Install the ZBrush side from the same commit. `dcc-mcp-zbrush install` downloads its plugin ZIP only from upstream's GitHub releases (`REPOSITORY` in `src/dcc_mcp_zbrush/install_lifecycle.py` is fixed to `dcc-mcp/dcc-mcp-zbrush`), so build the ZIP from this fork and hand it over with `--plugin-archive`:
   ```
   git clone https://github.com/erikitwatch/dcc-mcp-zbrush C:\ZBrushMCP-service\src
   git -C C:\ZBrushMCP-service\src checkout <commit sha>
   git -C C:\ZBrushMCP-service\src rev-parse HEAD
   python C:\ZBrushMCP-service\src\tools\pack_plugin.py --output C:\ZBrushMCP-service\plugin
   $zip = "C:\ZBrushMCP-service\plugin\dcc-mcp-zbrush-plugin-<version>.zip"
   $sha = (Get-FileHash $zip -Algorithm SHA256).Hash
   $env:ZBRUSH_USER_ASSETS_DIR = "<ZBrush Asset Directory>"
   & "<scripts>\dcc-mcp-zbrush.exe" install --version <version> --dcc-path "<path to ZBrush.exe>" --python python --plugin-archive $zip --sha256 $sha --dry-run --json
   & "<scripts>\dcc-mcp-zbrush.exe" install --version <version> --dcc-path "<path to ZBrush.exe>" --python python --plugin-archive $zip --sha256 $sha --yes --json
   ```
   Exit code 50 after the second command is expected: the install stays staged until it is verified. The SHA-256 only proves the ZIP is the file you just built, so build it on this PC from the pinned commit.

5. Restart ZBrush, then verify, and do not continue until it passes:
   `& "<scripts>\dcc-mcp-zbrush.exe" verify --version <version> --dcc-path "<path to ZBrush.exe>" --python python --json`

6. Run the sidecar at logon, bound to this PC only. Put the lines below in `C:\ZBrushMCP-service\start-sidecar.cmd` (a folder outside `C:\ZBrushMCP`), then register it as a task for the signed-in user (not SYSTEM: it must reach the ZBrush window):
   ```
   set DCC_MCP_GATEWAY_HOST=127.0.0.1
   set DCC_MCP_GATEWAY_PORT=9765
   set DCC_MCP_GATEWAY_REMOTE_PORT=0
   set DCC_MCP_GATEWAY_PERSIST=1
   "<scripts>\dcc-mcp-zbrush.exe" --mode sidecar
   ```
   ```
   $action = New-ScheduledTaskAction -Execute "C:\ZBrushMCP-service\start-sidecar.cmd"
   Register-ScheduledTask -TaskName "ZBrush MCP sidecar" -Trigger (New-ScheduledTaskTrigger -AtLogOn) -Action $action
   ```
   The four variables are dcc-mcp-core's own settings (`ENV_GATEWAY_HOST`, `ENV_GATEWAY_PORT`, `ENV_GATEWAY_REMOTE_PORT`, `ENV_GATEWAY_PERSIST` in `python/dcc_mcp_core/constants.py`, checked at core tag v0.22.5; this fork requires core 0.22.x). Host and port default to `127.0.0.1` and `9765` anyway; they are set so the binding is explicit.
   Check with `netstat -ano | findstr 9765`: the local address must be `127.0.0.1:9765`, never `0.0.0.0`. `DCC_MCP_GATEWAY_REMOTE_PORT=0` switches off the gateway's second listener.

7. Turn off `zbrush-scripting` and `execute_python` on the sidecar: this package has no setting for it yet. The skill is bundled and loaded at startup (`MINIMAL_SKILLS` in `src/dcc_mcp_zbrush/_skill_loader.py`), and `DCC_MCP_MINIMAL=0` does not remove it. A sidecar fix that removes `execute_python` is coming in a separate fixes PR. Until that lands, the remote server's allowlist is the only barrier: it refuses `execute_python` by name, so do not expose the tunnel to anything else. Do not delete the skill folder as a workaround: that also removes `get_session_info`, and an upgrade restores it.

8. Install the tunnel connector. The tunnel `mary-zbrush` and its public hostname are already configured in Cloudflare (path `^/mcp$` to `http://127.0.0.1:9765`); the PC only runs the connector. In Cloudflare Zero Trust, go to Networks, Tunnels, `mary-zbrush`, copy the Windows install command and run it in an admin PowerShell. Do not paste that command, or the token in it, anywhere else.

9. Test on the PC: `Invoke-RestMethod http://127.0.0.1:9765/health` must answer. Through the tunnel only `/mcp` is routed, and only with the Cloudflare Access service token that the remote server holds: a browser visit to the hostname shows Cloudflare Access's 403 page (not a login), and `/health` through the tunnel returns 404. That is correct. Test the whole chain from an MCP client connected to the remote server.

Keep ZBrush open while using it. If a tool call hangs, a ZBrush note dialog is probably open. The dialog tools are not available through the remote server (the sidecar's dialog backend supports macOS only), so someone at the PC must close the dialog.
