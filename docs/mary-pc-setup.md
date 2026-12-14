# mary-pc-setup.md: set up the ZBrush sidecar and tunnel on the PC

Steps for the Windows PC that runs ZBrush 2026.1 or newer, so the remote MCP server in [`worker/`](../worker/CONTEXT.md) can reach it. Run them in PowerShell as the PC's own user unless a step says admin. The sidecar install itself is described in [`install.md`](../install.md); this page adds the service, tunnel and folder steps.

1. Check the installed ZBrush version first. Run
   `(Get-Item "C:\Program Files\Maxon ZBrush 2026\ZBrush.exe").VersionInfo.ProductVersion`
   (adjust the path to the real install). Upstream issues #83 and #106 report install and verify failing on ZBrush 2026.2.1 and 2027. If the version is one of those, stop here and tell the person who runs the remote server before installing.

2. Install the sidecar with a fixed release version (the lifecycle rejects `latest`):
   `python -m pip install "dcc-mcp-zbrush==<version>"`

3. Create the only folder the remote server may read or write:
   `New-Item -ItemType Directory -Force C:\ZBrushMCP`

4. Install the ZBrush side. Set the ZBrush Asset Directory, preview, then apply:
   ```
   $env:ZBRUSH_USER_ASSETS_DIR = "<ZBrush Asset Directory>"
   dcc-mcp-zbrush install --version <version> --dcc-path "<path to ZBrush.exe>" --python python --dry-run --json
   dcc-mcp-zbrush install --version <version> --dcc-path "<path to ZBrush.exe>" --python python --yes --json
   ```
   Exit code 50 after the second command is expected: the install stays staged until it is verified.

5. Restart ZBrush, then verify, and do not continue until it passes:
   `dcc-mcp-zbrush verify --version <version> --dcc-path "<path to ZBrush.exe>" --python python --json`

6. Run the sidecar at logon, bound to this PC only. Put the lines below in `C:\ZBrushMCP-service\start-sidecar.cmd` (a folder outside `C:\ZBrushMCP`), then register it as a task for the signed-in user (not SYSTEM: it must reach the ZBrush window):
   ```
   set DCC_MCP_GATEWAY_HOST=127.0.0.1
   set DCC_MCP_GATEWAY_PORT=9765
   set DCC_MCP_GATEWAY_REMOTE_PORT=0
   set DCC_MCP_GATEWAY_PERSIST=1
   dcc-mcp-zbrush --mode sidecar
   ```
   ```
   $action = New-ScheduledTaskAction -Execute "C:\ZBrushMCP-service\start-sidecar.cmd"
   Register-ScheduledTask -TaskName "ZBrush MCP sidecar" -Trigger (New-ScheduledTaskTrigger -AtLogOn) -Action $action
   ```
   Check with `netstat -ano | findstr 9765`: the local address must be `127.0.0.1:9765`, never `0.0.0.0`. `DCC_MCP_GATEWAY_REMOTE_PORT=0` switches off the gateway's second listener.

7. Turn off `zbrush-scripting` and `execute_python` on the sidecar: this package has no setting for it. The skill is bundled and loaded at startup (`MINIMAL_SKILLS` in `src/dcc_mcp_zbrush/_skill_loader.py`), and `DCC_MCP_MINIMAL=0` does not remove it. The remote server blocks `execute_python` itself, so nothing here depends on the sidecar. Do not delete the skill folder as a workaround: that also removes `get_session_info`, and an upgrade restores it.

8. Install the tunnel connector. In Cloudflare Zero Trust, go to Networks, Tunnels, `mary-zbrush`, copy the Windows install command and run it in an admin PowerShell. Do not paste that command, or the token in it, anywhere else. The tunnel's public hostname must point at `http://127.0.0.1:9765`.

9. Test: `Invoke-RestMethod http://127.0.0.1:9765/health` answers on the PC. From outside, the hostname answers only with the Cloudflare Access service token that the remote server holds; a browser visit must show the Access login, not ZBrush.

Keep ZBrush open while using it. If a tool call hangs, a ZBrush note dialog is probably open; the `zbrush-dialog` tools can read and answer it.
