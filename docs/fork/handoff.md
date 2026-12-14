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

## Next, in order

1. Worker PR review and deploy.
2. The bug and performance fixes PR (an audit is under way).
3. Install the sidecar and the tunnel connector on MurryPC.

## For Erik to decide or confirm

1. **MurryPC's ZBrush version.** The adapter needs ZBrush 2026.1 or later.
2. **Whether to add the Claude PR review workflow** to this fork. It has none, so nothing reviews a PR here but CI.
3. **GitHub Actions on the fork.** GitHub may disable Actions on a fork. It is enabled on this one now. If a PR shows
   no checks, enable them: repo Settings, Actions, General, "Allow all actions and reusable workflows"; or
   `gh api -X PUT repos/erikitwatch/dcc-mcp-zbrush/actions/permissions -F enabled=true -f allowed_actions=all`.
4. **Merging this PR.** It changes `CLAUDE.md` and `.github/`, so Erik merges it himself.
