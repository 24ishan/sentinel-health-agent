---
name: sentinel-verify
description: Select and run proportionate local verification for Sentinel changes and report hosted CI evidence separately.
---

# Verify a change

Follow [AGENTS.md](../../../AGENTS.md) and consult [project state](../../../docs/PROJECT_STATE.md).
Use the requested scope, Git status and affected contracts to choose checks.
For a plan-only request, propose commands without executing them.

## Choose checks

Use the [local instructions](../../../README.md#ci-and-local-verification)
and [CI workflow](../../../.github/workflows/ci.yml) for current commands.
Respect explicit requests for full verification or narrower checks.

- Documentation or skills only — inspect diffs, links and relevant metadata.
  Skip application tests.
- Focused Python edits — run Ruff lint and format checks on affected paths
  and select relevant pytest modules or node IDs under `tests/unit`.
- Shared contracts or broad changes — expand to affected callers and run
  the full unit suite when narrower tests cannot establish compatibility.
- Dependency changes — check declared versions and run `python -m pip check`.
  A clean install needs an authorized disposable environment. Never change
  the developer's environment implicitly.
- For CI parity, use both jobs' checks. Reuse recent matching evidence when
  appropriate and identify which revision and environment it covers.

## Execution boundaries

Set `SENTINEL_TEST_PG17=0` and `SENTINEL_TEST_KAFKA=0` for unit runs.
Always scope pytest explicitly. Use check-only formatting and lint commands.
Run `git diff --check` and check staged or new files separately as applicable.

Disposable integration tests require separate explicit authorization.
Use only the [documented isolated fixtures](../../../docs/alert-persistence-foundation.md#phase-91c-verification)
for affected scenarios. Never substitute application services or credentials.
If a prerequisite is missing, report the gap and continue independent checks.

## Report evidence

List commands run, outcomes, counts, duration when available, failures, skips
and unverified areas. Explain the first actionable failure without fixing it.
Report hosted status separately with the matching revision and run when known.
Mark it unknown if evidence is unavailable. Local success cannot establish it.
