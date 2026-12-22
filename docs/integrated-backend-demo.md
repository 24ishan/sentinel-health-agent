# Integrated backend demonstration

The [shared test host](../tests/integrated_backend_demo.py) follows one synthetic alert through two independent paths. An authorized agent reads an alert projection and saves a conversation turn. A separate reviewer inspects and releases a private candidate for that same alert. The agent cannot approve advice. This is a test-only rehearsal. The application, enrichment worker and existing [four-case browser demo](authentication.md#local-synthetic-security-demo) are unchanged.

Choose the offline rehearsal below or see the separately gated [controlled infrastructure](#controlled-infrastructure) procedure.

## Local report viewer

Both modes use a [standalone HTML file](../tests/integrated_backend_demo.html). From the repository root, generate a fresh offline file in a terminal with the [retained environment](authentication.md#offline-verification). The command prints the new path outside the repository and the completion status. Earlier files remain untouched.

```sh
export SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0
bin=../.sentinel-phase12-venv/bin
$bin/python - <<'PY'
import asyncio
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from tests.integrated_backend_demo import run_offline

report = asyncio.run(run_offline())
with NamedTemporaryFile("w", dir="..", prefix="sentinel-report-", suffix=".json",
                       encoding="utf-8", delete=False) as output:
    json.dump(report, output, indent=2)
    output.write("\n")
print(Path(output.name).resolve())
print("Complete" if report["complete"] else "Incomplete")
PY
```

Double-click `tests/integrated_backend_demo.html` in the file manager or use the browser’s **Open File** command. Choose **Open report** and select the newly printed JSON path. Expand any timeline row with a click or Enter, or choose **Expand all**. Generate and select a new file to view another run. No web server, network request, package installation or browser storage is needed. The JSON file remains on disk until you remove it.

The viewer checks each mode’s plain JSON vocabulary, exact stage order and deterministic counts up to 64 KiB. Expected values validate the selected data. Only observed rows appear. An incomplete offline run can include all rows if a final check failed. Missing stages remain unverified and the report supplies no failure cause. An unreadable, inconsistent or unsupported file clears previous results and produces a generic warning. A matching file is not proof of origin. Use only reports you generated locally.

Optional viewer checks use Node 22+ built-ins on a **complete offline** report. Node is unnecessary for opening the HTML. Substitute the printed path below.

```sh
node tests/test_integrated_viewer.mjs /path/to/sentinel-report-example.json
```

## What executes offline

| Boundary | Exercised in process | Simulated or deferred |
| --- | --- | --- |
| Alert | The existing event validator handles normal, abnormal, replayed and malformed readings. A per-run set of rows compares the replay with its original event. | No broker, offsets, rejection persistence, SQL writes or durability. The frozen alert event remains available independently of review. |
| Knowledge | A scripted selector reads the retrieved source. `RegistryAnswer` validates the exact excerpt and provenance. The script builds `GeneratedAdvice` from the event category and verified quote. Empty retrieval stops the run before submission. | A fixed search double supplies a synthetic chunk. No embeddings, pgvector search, clinical model or generation lease. |
| Access | Ephemeral RSA credentials pass through JWT verification and identity binding. The agent uses the FastAPI bearer dependency over HTTPX ASGI transport. Authorization checks the requested patient against a trusted grant on every request that authenticates. | In-memory bindings, membership and grant facts. The review gate uses a separate authenticated fixture principal and an explicit target and operation check. No staff role policy or login UI. |
| Tools | The graph routes a summary, limits tool arguments and requires a unique current-turn excerpt. `MCPExecutor` validates discovery and calls the [fictional profile tool](../tests/fixtures/synthetic_mcp_server.py) through an injected in-process session. A separate scoped reader projects the validated alert. | The MCP handshake and transport are simulated. No subprocess. The MCP fixture's static alerts are never substituted for the scenario event. The model is scripted. |
| Conversation | `Conversations` and `ConversationStore` claim, publish and reload through a fresh coordinator. Rejected turns preserve the saved pair, skip publication and release ownership. | The [transaction double](../tests/unit/test_agent_sessions.py) holds rows in memory. No crash recovery or real locking is demonstrated. |
| Audit | `project_turn` receives each final coordinator outcome with a new host UUID. Only terminal status and counters reach the report. Requests blocked before the agent have no turn projection. | No durable sink, cancellation audit or complete accountability. |
| Review | `AdviceReview` binds the candidate to the alert ID, event UUID, organization and patient. Fresh checks protect inspection, approval and ordinary reading. The script verifies exact content before and after release. | Single event loop, scripted reviewer, synthetic 30-second validity window. Release affects only the private gate. No alert-table publication or change to history readers. |

The host owns all scripts, selectors, keys, grants and decisions. The alert reader never sees candidate advice. The existing [enrichment worker still bypasses review](alert-persistence-foundation.md#standalone-synthetic-advice-review). Real integration must preserve independent alert availability and address private durable handoff, lease release, recovery, authorization and every publication path.

## Offline report contract

Await `tests.integrated_backend_demo.run_offline()` once per run. The function accepts no browser inputs. It creates isolated state, disables tracing for the scenario and uses a cooperative deadline. It returns a JSON-compatible object with `mode` set to `offline`, a Boolean `complete` and ordered `stages`.

- Each row has a fixed stage label. Event rows carry aggregate counts. Review and checkpoint rows carry checked decisions, state or completed generation.
- HTTP rows include the actual response status, grant checks, profile dispatches and alert reads. Only coordinated turns include audit status, model attempts, graph steps and tool counts. The host checks the exact response body and headers internally.
- The expected schedule includes a bad signature (401), unassigned patient (403), summary (200), forbidden history (403), unsupported and ambiguous output (502 each), and revoked patient grant (403). Pending read, agent approval, duplicate approval and post-revocation read must be blocked. Expected denials are successful checks.
- Append a row only after its checks succeed. Unexpected exceptions or unmet expectations return `complete=false` with the verified prefix. Cancellation propagates. The viewer must display incomplete runs explicitly, leave missing stages unverified and use a fresh returned report. Never infer success from an expected schedule, a saved example or a previous run.
- Keep raw credentials, identities, identifiers, clinical fields, model text, retrieved content, history, advice, UUIDs, lease details and exception messages out of display data. The viewer receives no backend capabilities.

## Controlled infrastructure

Part B2 adds a [dedicated pytest scenario](../tests/integration/test_integrated_backend_demo_controlled.py) and [controlled adapters](../tests/controlled_backend_demo.py). Execution requires independent implementation and isolation review followed by explicit authorization. The HTML page cannot run it. A controlled report has 21 stages. The scenario checks the following conditions.

1. Start with a fresh alert database and a separate fresh registry database on the same owned PG17 instance. Use the Kafka fixture’s ORM schema for alerts and rejections. Apply 004, 005 and 006 only to the first database and seed fictional subjects, identity bindings, a membership, ownership and one patient grant. Enable vector and create registry tables only in the second database.
2. Prepare two one-page synthetic PDFs, reserve and stage their chunks with deterministic orthogonal unit vectors and publish both indexes. Remove the temporary inputs. The query vector selects one expected document ahead of the distractor.
3. Send a normal reading, abnormal reading, exact replay and malformed JSON in that order on one new Kafka partition. Check broker commits from zero through four and independently observe each PostgreSQL prefix. Require one unchanged pending alert and one rejection matching the record location, error code and payload digest. Stop the delivery coordinator before private review.
4. Use the persisted event for the knowledge query. Compare the nearest pgvector result against the prepared text, distance, document, publication generation, revision, content digest, index, configuration and chunk provenance. Only then may the shared selector and `RegistryAnswer` construct a candidate.
5. Reuse the seven in-process requests, four audit projections and independent review decisions. Verify a real synthetic MCP stdio profile response and use a separate scoped SQL reader for the exact alert and owner. Check PostgreSQL checkpoint generation one, idle leases, absence of publication attempts for rejected turns, and denial after deactivating the grant. Require one exited child, three scoped alert reads and eleven grant lookups across the whole run. Confirm that the original alert still has no advice and that the rejection and committed offset remain unchanged.
6. The report replaces the offline event row with `kafka_persistence` and appends aggregate `resource_checks` and `cleanup`. A test-local pytest hook writes a unique `sentinel-controlled-*.json` beside the repository only after the call and teardown pass and the session reports success. The viewer rejects partial controlled reports and mismatched modes or counts. No file from an older run is evidence for this one.

The model, embeddings and review decisions remain scripted. Audit metadata and release are in memory. The alert is committed independently of candidate generation or approval. Persistence here means committed database state observable during the run. The fixture deliberately destroys its databases. This does not establish restart recovery, durable advice release, reviewer policy, clinical correctness, production disclosure controls or activation readiness.

### Controlled result

The owner executed the approved B2 scenario once, with **1 pass in 8.30 seconds**. ChatGPT independently inspected the complete 21-stage report. The local report has SHA-256 `07ae4a37f2c2ce0908a425eb7fe0ea31c027de570eccb634c72ced2039bb8010` and stays outside version control.

| Boundary | Observed outcome |
| --- | --- |
| Delivery and retrieval | Four records, committed offset four, one alert and one rejection. Two documents published and one matching chunk retrieved with verified provenance. |
| Access and tools | Seven ASGI requests. Invalid signature 401, wrong patient 403, summary 200, forbidden tool 403, unsupported and ambiguous output 502 each, revoked grant 403. Eleven grant checks across the run, one MCP child and three scoped alert reads. |
| Checkpoints and review | Four audited turns. Generation one reloaded and preserved. Pending access and unauthorized approval denied. Inspection and released content matched. Duplicate approval and post-revocation access denied. Release left the durable alert unchanged. |
| Disposal | The cleanup stage passed after fixture teardown. The owner separately found no containers under either ownership label. |

This result covers one synthetic run only. Any repeat requires fresh authorization. See [project state](PROJECT_STATE.md#integrated-backend-demonstration-part-b2) for separate review and offline evidence.

### Proposed controlled execution

Use a Linux terminal with working asyncio wakeups and the retained environment. Obtain separate approval first. Require local Unix-socket Docker access, local `pgvector/pgvector:pg17` and `apache/kafka:3.7.1` images, and no other selected tests. The module checks the endpoint and images before container setup. Both [PG17](../tests/integration/test_alert_migration.py) and [Kafka](../tests/integration/kafka_test_support.py) fixtures use `--pull=never`, unique names and ownership labels, loopback port checks and private tmpfs. The Kafka group name is fixed inside a new cluster with a unique topic. PG credentials are generated per fixture. The [child tracker](../tests/integration/agent_stdio_support.py) checks the owned process and Linux process disappearance.

Start with all four flags disabled in the parent shell. Scope opt-ins to this single command only. Keep capture enabled and omit traceback and captured diagnostics from shared evidence.

```sh
SENTINEL_TEST_INTEGRATED_DEMO=1 SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=1 SENTINEL_TEST_MCP_STDIO=1 \
  timeout --foreground --signal=INT 300s ../.sentinel-phase12-venv/bin/python -m pytest -q \
  tests/integration/test_integrated_backend_demo_controlled.py --tb=no --show-capture=no -ra
```

The async scenario has a 120-second deadline alongside the fixture and transport timeouts. The outer deadline requests interruption so cleanup can finish. Allow teardown time. Verify one pass, a new report path and disposal of the owned containers, tmpfs and child. On any failure or interruption stop, check exact ownership before any cleanup and report any remaining resources. Never retry automatically or use application infrastructure. Do not infer cleanup from a timeout or lost process. Only open the new file from a successful run in the local viewer.

## Focused offline verification

From the repository root, use the [retained environment](authentication.md#offline-verification).

```sh
export SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0
bin=../.sentinel-phase12-venv/bin
$bin/python -m pytest -q tests/unit/test_controlled_backend_demo.py tests/unit/test_integrated_backend_demo.py tests/unit/test_durable_kafka_consumer.py tests/unit/test_alert_ingestion.py tests/unit/test_registry_publication.py tests/unit/test_registry_retrieval.py tests/unit/test_registry_answer.py tests/unit/test_security_scenario.py tests/unit/test_agent_sessions.py tests/unit/test_agent_mcp.py tests/unit/test_agent_audit.py tests/unit/test_advice_review.py --tb=short -ra
$bin/python -m pytest -q tests/integration/test_integrated_backend_demo_controlled.py --setup-show -rs --tb=short
files=(tests/integrated_backend_demo.py tests/controlled_backend_demo.py tests/integration/test_integrated_backend_demo_controlled.py tests/unit/test_controlled_backend_demo.py)
$bin/ruff check "${files[@]}"
$bin/ruff format --check "${files[@]}"
```

Expect exactly one skip before setup for the integration module. The [offline host tests](../tests/unit/test_integrated_backend_demo.py) include changed evidence, failed dependencies, redaction, isolated concurrent runs and cancellation. The [adapter tests](../tests/unit/test_controlled_backend_demo.py) simulate commits, stale evidence, authorization and teardown. The viewer tests use a controlled parser fixture only in memory. Neither these checks nor the [prior PostgreSQL security scenario](authentication.md#controlled-combined-results) establish a controlled demonstration result.
