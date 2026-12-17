# Sentinel Health Agent — Copilot instructions

Read [AGENTS.md](../AGENTS.md) for the canonical engineering rules and [project state](../docs/PROJECT_STATE.md) for current priorities. Documentation does not authorize future work.

- Check Git status and preserve existing work. Inspect relevant code before proposing focused changes. Preserve contracts and explain trade-offs and any new dependency.
- Obtain approval before substantial or destructive changes, environment configuration edits, commits or pushes. Never expose secrets or overwrite local data.
- Add or update tests for behavior changes. Run relevant pytest and Ruff checks after Python changes. Report what actually ran, any blockers and remaining risks.
