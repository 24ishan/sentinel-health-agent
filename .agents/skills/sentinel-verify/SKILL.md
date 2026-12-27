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

Set `SENTINEL_TEST_INTEGRATED_DEMO=0`, `SENTINEL_TEST_PG17=0`, `SENTINEL_TEST_KAFKA=0` and
`SENTINEL_TEST_MCP_STDIO=0` for unit runs.
Always scope pytest explicitly. Use check-only formatting and lint commands.
Run `git diff --check` and check staged or new files separately as applicable.

Disposable integration tests require separate explicit authorization.
Use only the [documented isolated fixtures](../../../docs/alert-persistence-foundation.md#phase-91c-verification)
for affected scenarios. Never substitute application services or credentials.
If a prerequisite is missing, report the gap and continue independent checks.

For standalone conversation changes, follow the [bounded agent checks](../../../docs/agent-orchestration.md#offline-verification).
Keep the [PG17 conversation suite](../../../docs/agent-orchestration.md#controlled-postgresql-verification)
separate from unit runs. It applies migration 004 only inside the owned fixture
and starts a synthetic writer process. Require independent review and explicit
authorization before running it.

Use the [MCP verification procedure](../../../docs/agent-orchestration.md#mcp-verification)
in a disposable Python environment. Keep SENTINEL_TEST_MCP_STDIO=0 for unit tests.
The real stdio test starts child processes and requires independent review and
separate authorization. Verify owned child exit afterwards.
The [combined scenario](../../../docs/agent-orchestration.md#combined-verification)
requires explicit authorization for both stdio and disposable PG17. Scope it
to its own module and verify child, container and tmpfs cleanup. Disable all
three integration flags before the full offline regression.

For standalone authorization changes, use the [offline reader checks](../../../docs/authorization.md#offline-verification).
The [migration 005 suite](../../../docs/authorization.md#disposable-postgresql-verification)
requires independent review and separate authorization. Use only the owned PG17
fixture's fresh synthetic databases and verify container and tmpfs cleanup.

For standalone authentication, use the [Phase 12 environment and offline checks](../../../docs/authentication.md#offline-verification).
Verify the interpreter and pinned dependencies before reuse. Use ephemeral keys,
synthetic tokens, simulated sessions and the isolated ASGI application only.
Never supply real credentials or start the application.
The [binding suite](../../../docs/authentication.md#disposable-postgresql-verification)
requires independent review and separate authorization. Scope pytest to that
module, use migrations 005 and 006 only in the owned fixture's fresh synthetic
databases and verify container and tmpfs cleanup.

For [combined security verification](../../../docs/authentication.md#combined-security-verification),
disable all three integration flags. Rehearse the 13-request schedule with
simulated sessions and host-selected extractive output. Check unique success,
unsupported and ambiguous rejection, separate checkpoint tests and unchanged
demo behaviour. Check the disabled PG17 gate separately with `--setup-show`.
Expect one skip before fixture setup. Only after independent review and
explicit authorization, run the isolated security module with PG17 enabled
and Kafka and MCP disabled. Verify fixture ownership and cleanup as above.
Report only case labels, HTTP statuses and dispatch counts from requests.

For the [local synthetic security demo](../../../docs/authentication.md#local-synthetic-security-demo),
use in-process ASGI checks with all integration flags disabled. Keep the launcher
mocked during tests. A browser launch requires independent review and separate
authorization. Use only the fixed loopback command and stop it with Ctrl+C.

For the [integrated demo](../../../docs/integrated-backend-demo.md#focused-offline-verification),
keep all four flags disabled. Check the offline host, adapter doubles, viewer
and one pre-setup skip with `--setup-show`. Never present parser fixtures as
observed infrastructure results. Only after independent isolation review and
separate explicit authorization use the [bounded single-test command](../../../docs/integrated-backend-demo.md#proposed-controlled-execution).
Require both local images, a local Docker socket and the existing owned fixtures.
Verify child, container and tmpfs cleanup and a fresh controlled report. Stop
on failure without automatic retry. Keep the dedicated gate off for other suites.

For [public cache verification](../../../docs/cache-verification.md), keep
both dedicated cache gates and all four integration gates off for offline
rehearsal. Expect two skips before fixture setup. Require separate approvals
for the single-node scripted PG17 check, the four-request generation
diagnostic and the bounded local model comparison. The diagnostic uses
only the explicitly approved Ollama origin with all six gates off.
Verify each owned fixture's teardown independently of its JSON report.

## Report evidence

List commands run, outcomes, counts, duration when available, failures, skips
and unverified areas. Explain the first actionable failure without fixing it.
Report hosted status separately with the matching revision and run when known.
Mark it unknown if evidence is unavailable. Local success cannot establish it.
