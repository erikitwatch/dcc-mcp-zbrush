#!/usr/bin/env bash
# A pull request that changes code also changes an ICM file (AGENTS.md, docs/fork/, worker/CONTEXT.md,
# docs/mary-pc-setup.md), or its body has a line "ICM: unchanged - <a reason of three words or more>".
# A floor, not proof the right file changed.
# Reads BASE and HEAD (default origin/main and HEAD, for a local run) and BODY from the environment.
set -euo pipefail
BASE=${BASE:-origin/main}
HEAD=${HEAD:-HEAD}
if ! git rev-parse --verify --quiet "$BASE" >/dev/null; then
  echo "Base $BASE isn't here: fetch it (git fetch origin main) or set BASE." >&2
  exit 2
fi
changed=$(git diff --name-only "$BASE...$HEAD")
code=$(printf '%s\n' "$changed" | grep -E '^(src|bridge|worker|scripts)/' || true)
if [ -z "$code" ]; then
  echo "No code changed."
  exit 0
fi
icm=$(printf '%s\n' "$changed" | grep -E '^(AGENTS\.md|docs/fork/|worker/CONTEXT\.md|docs/mary-pc-setup\.md)' || true)
if [ -n "$icm" ]; then
  echo "ICM files changed with the code:"
  printf '%s\n' "$icm"
  exit 0
fi
if printf '%s\n' "${BODY:-}" | grep -qiE '^[[:space:]]*ICM: unchanged[^[:alnum:]]*([^[:alpha:]]+[[:alpha:]]+){3,}'; then
  echo "The pull request says why no ICM file changes."
  exit 0
fi
echo "This pull request changes code but no ICM file (AGENTS.md, docs/fork/, worker/CONTEXT.md, docs/mary-pc-setup.md):"
printf '%s\n' "$code"
echo "Update the handoff, log, decision or contract the change makes stale (AGENTS.md, \"Keeping ICM current\"),"
echo "or add a line to the pull request body: 'ICM: unchanged - <why nothing an agent reads is now wrong>'."
exit 1
