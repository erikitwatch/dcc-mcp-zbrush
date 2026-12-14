# 4. The fork is organized for agents by ICM (Dec 2026)

Decided (Erik, Dec 14, 2026): "let's keep everything ICM compliant". The fork follows ICM (Interpretable Context
Methodology), as Erik's other repos do (workers-erp decisions 41 and 83): `AGENTS.md` is the entry file and
`CLAUDE.md` is the one line `@AGENTS.md`; the fork's own documents live in `docs/fork/` (catalog, handoff, dated log,
one file per decision with a generated index).

- **Kept current in every pull request:** a PR updates each ICM file its change makes stale. CI
  (`.github/workflows/fork-icm.yml`) runs `scripts/check-icm-updated.sh`, which fails a PR that changes `src/`,
  `bridge/`, `worker/` or `scripts/` and no ICM file, unless its body says `ICM: unchanged - <reason>`.
- **Upstream stays mergeable:** upstream's agent notes stay unchanged below the fork section of `AGENTS.md`; no
  upstream file moves.
- **Rejected:** building agents or skills to carry context instead (Erik prefers structure).
