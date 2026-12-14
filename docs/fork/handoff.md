# docs/fork/handoff.md: where the fork stands, what's next, what waits on Erik

Keep this file current in every pull request. Rules: `AGENTS.md`. Choices: [decisions.md](decisions.md). What
happened, by date: [log/2026-12-14.md](log/2026-12-14.md).

## Where things stand

- The fork `erikitwatch/dcc-mcp-zbrush` exists ([decision 1](decisions/001-fork-dcc-mcp-zbrush-for-marys-zbrush-mcp.md)).
- The tunnel `mary-zbrush`, its DNS (`mary-zbrush.wmtech.app`) and the Access application exist
  ([decision 2](decisions/002-remote-access-through-a-cloudflare-tunnel.md)).
- The Worker `mary-zbrush-mcp` is placeholder-only, awaiting its pull request.
- Mary has not connected yet.
- This repo has the ICM scaffold: `AGENTS.md` as the entry file, `docs/fork/`, the ICM check and its workflow.
- The audit fixes are in a draft pull request (branch `fork-fixes-1`): 13 findings plus the `is_zbrush_available()`
  cache, one commit each. The suite and ruff were not run on the authoring PC (it has no usable Python); CI is the
  first run. `execute_python` is now opt-in only ([decision 5](decisions/005-sidecar-never-exposes-execute-python-by-default.md)).

## Next, in order

1. Worker PR review and deploy.
2. The bug and performance fixes PR: get CI green, then run the live ZBrush checks below.
3. Install the sidecar and the tunnel connector on MurryPC.

## Needs a live ZBrush (mocks cannot show these)

1. A modal Note open, then any tool call: `ZBRUSH_BLOCKED` within about 3 s, nothing queued on the main thread.
2. `capture_turntable` with `polyframe`: `Transform:PolyF` reads and sets as the code assumes, the original state comes
   back, and 72 frames fit the scaled timeout.
3. `import_to_scene`: first import into an empty tool (`query_mesh3d(0)` reads 0 points), the `Tool:SubTool:Delete`
   control, and the returned subtool index.
4. `refine_active_subtool`: restoring the Polish and Inflate sliders must not undo the deformation they applied; if it
   does, the restore has to go.
5. `export_active_subtool_obj`: a dot-prefixed staging file name is accepted by `set_next_filename`.
6. The async tools (`remesh`, `bake`, `turntable`) through the MCP HTTP server: the `job_id` comes back at once and
   `jobs_get_status` ends `completed` with the sidecar's host dispatcher.
7. The exclusive bind on Windows: ZBrush restarts must still get port 9876 back.

## For Erik to decide or confirm

1. **MurryPC's ZBrush version.** The adapter needs ZBrush 2026.1 or later.
2. **Whether to add the Claude PR review workflow** to this fork. It has none, so nothing reviews a PR here but CI.
3. **GitHub Actions on the fork.** GitHub may disable Actions on a fork. It is enabled on this one now. If a PR shows
   no checks, enable them: repo Settings, Actions, General, "Allow all actions and reusable workflows"; or
   `gh api -X PUT repos/erikitwatch/dcc-mcp-zbrush/actions/permissions -F enabled=true -f allowed_actions=all`.
4. **Merging the fixes PR.** It changes upstream's agent docs (`llms.txt`, `docs/agent-docs.yaml`, the upstream part of
   `AGENTS.md`), so Erik merges it himself. It is a draft until CI has run the suite.
