# 2. Remote access goes through a Cloudflare Tunnel to a Worker (Dec 2026)

Decided (Erik, Dec 13–14, 2026): Mary reaches ZBrush through a remote MCP at `https://mcp.wmtech.app/mary/zbrush`,
served by the Worker `mary-zbrush-mcp` in the Watchman IT Cloudflare account, with OAuth like Erik's other MCP
Workers.

- **The path:** the Worker reaches the dcc-mcp gateway at `127.0.0.1:9765` on Mary's PC through Cloudflare Tunnel
  `mary-zbrush`, hostname `mary-zbrush.wmtech.app`. Cloudflare Access gates that hostname to one service token,
  `mary-zbrush-worker`, which expires 2027-12-14. The token is stored only as Worker secrets.
- **Rejected for now:** a custom outbound relay connector (it may replace the tunnel later), and WARP (it is
  outbound only, so a Worker cannot reach the PC through it).
- **Never** put tunnel tokens or the service token in the repo, a pull request or a log.
