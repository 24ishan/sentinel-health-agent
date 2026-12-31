# Sentinel Operations

Use **Operations** in the existing Streamlit sidebar. The workspace is read-only.
The four clinical pages retain their own behavior and access limitations.
Use synthetic data on a trusted, single-user local machine only. Do not forward
ports or expose either server to other users.

## Historical views only

From the repository root with the retained Python 3.11 environment, run

```sh
SENTINEL_OPERATIONS=0 STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
  ../.sentinel-phase12-venv/bin/python -m streamlit run app/dashboard/home.py \
  --server.address 127.0.0.1 --server.port 8501 --server.headless true
```

Open [Sentinel](http://127.0.0.1:8501) → **Operations** →
**Evaluation & benchmarks**. Choose an experiment from the dropdown.
These views need no API or database. Stop Streamlit with Ctrl+C before switching
to the two-terminal procedure below.

| Historical view | Evidence and scope |
| --- | --- |
| Scripted evaluation | [Phase 14.3](PROJECT_STATE.md#phase-143-local-verification) compares joint success on paired outcomes. The candidate includes deliberate execution failures. |
| Hybrid retrieval | [Registry comparison](knowledge-registry.md) uses macro Recall@3 for Q7–Q15. Ranking agreement does not establish answer accuracy. |
| Public FAQ cache | [Revised comparison](cache-verification.md#revised-controlled-results) excludes warm-up. The observed hits were exact. |
| Kafka restart | [Controlled run](compose-demo.md#controlled-restart-results) measures graceful recovery with enrichment off. |

The [page](../app/dashboard/pages/5_Operations.py) contains fixed, reviewed
summary values from those records. No report upload, model execution, continuous
measurement or linkage to current alerts occurs. Preserve provenance and check
the denominators against the source before updating any values.

### Individual response assessment

Under **Scripted evaluation**, choose **Synthetic case** Q1–Q18. Inspect
the recorded candidate's ordered D labels, Recall@1/3 and reciprocal rank
when labeled, stage exits, coverage, citations, outcome and attribution.
Q6 had an empty result. Q9 retained a ranking before a generation timeout.
Q11 had no observed ranking. Both operational failures are unassessed.
Q16–Q18 test abstention with no relevant documents, so ranking quality
is undefined. Case verdicts assess the scripted pipeline, including empty
retrieval. A missing generation is never graded as an observed response.

The [sanitized projection](../app/dashboard/phase14.json) comes from the
original local Phase 14.3 `composed-report.json` (source SHA-256
`3d9c16e507cce6839b2a8faf8018a15bd87d88107720719c2fe4eda767d9c37f`).
**Experiment identity** exposes candidate/reference run IDs and exact
dataset, configuration and scorer fingerprints. Only candidate case rows
were in that report. The [offline parity check](../tests/unit/test_operations.py)
compares all cases with the [frozen contract](../tests/evaluation_contract.py)
and [scripted scorer](../tests/composed_evaluation.py), excluding transient
stage IDs and timings. The dashboard reads packaged data only.

Free-form clinical advice has no compatible extractive citation contract,
approved rubric or event-to-case binding. Leave it **unassessed**. Do not
assign historical verdicts by similarity, grade clinical safety from structural
validation, or call a judge model.

## Clinical dashboard and live Operations

Use an already approved, configured synthetic PostgreSQL database with the
clinical tables and the 001/002 alert and rejection schema. Confirm the target
before starting. The disposable staff and Compose databases were separate.
This procedure starts no database, worker, broker or model, applies no schema
and publishes nothing. It requires both local ports to be free. If the normal
API already occupies 8000, arrange a controlled switch before continuing.

**Terminal 1** from the repository root starts the existing FastAPI application
with two additional protected local read routes. The empty Ollama setting prevents optional
RAG initialization in this walkthrough. Leave it empty.

```sh
OLLAMA_HOST='' ../.sentinel-phase12-venv/bin/python -m app.backend.operations
```

At the hidden prompt enter a new, unpredictable, high-entropy temporary phrase
of 24–128 printable ASCII characters without leading or trailing spaces.
Never reuse the staff phrase or a real password. Do not put it in a command,
URL or configuration file. Wait for Uvicorn to confirm it is listening on
127.0.0.1:8000. Stop on a bind failure. Optional RAG unavailability is expected.

**Terminal 2** from the same root starts Streamlit with the operator form enabled.

```sh
SENTINEL_OPERATIONS=1 SENTINEL_BACKEND_URL=http://127.0.0.1:8000 \
  STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
  ../.sentinel-phase12-venv/bin/python -m streamlit run app/dashboard/home.py \
  --server.address 127.0.0.1 --server.port 8501 --server.headless true
```

1. Open [Sentinel](http://127.0.0.1:8501). Use **Live Alerts** to inspect
   recent persisted rows or **Alert History** to filter by synthetic patient.
   Patient Onboarding and Nurse Chatbot remain available in the sidebar.
   Creating records or calling a model is unnecessary. Chat requires separate
   model configuration.
2. Choose **Operations → Overview**. Enter the temporary phrase in the masked
   field and click **Read snapshot**. Decline password saving. Each refresh
   requires another submission. A failed refresh clears the previous metrics.
3. Select **Operations → Alert explorer**. Start on page 1, enter the same
   temporary Operations phrase and click **Read tracked alerts**. Expand an
   alert by its state, event time and temporary reference. To read another
   page or refresh, set the page and enter the phrase again. An unsuccessful
   submission removes the displayed rows.
4. Use **Evaluation & benchmarks** to compare historical experiments independently.
5. Close the browser tab, press Ctrl+C in terminal 2, then Ctrl+C in terminal 1.
   Wait for both processes to exit. Discard the phrase. Leave existing
   infrastructure running.

## Phase 15 inspection

For the historical view alone use [Streamlit only](#historical-views-only).
In **Evaluation & benchmarks → Scripted evaluation**, compare 15/16 and
8/16 paired successes. Inspect Q9 and Q11 to see why two of 18 cases
are excluded. These results describe scripted cases only.

For a separately approved read-only inspection of the verified retained
007/008 database, follow the [two-terminal steps](#clinical-dashboard-and-live-operations)
with this replacement for terminal 1. Leave all workers stopped.

```sh
OLLAMA_HOST='' ../.sentinel-phase12-venv/bin/python -m app.backend.operations --trace-details
```

Compare **Overview** with the last Batch 2 snapshot (132 alerts, 129 legacy,
three completed, three rejections and no queued work). In **Alert explorer**
expand the most recent completed alert on page 1. Compare the worker timings,
two ordered distances, model and token counts with the
[recorded execution](operations-activation.md#batch-2-controlled-activation).
Provider times overlap worker time. Do not add them together. The earlier
007 attempt lacks 008 details and the oldest tracked alert has no attempt
record. Missing observations differ from zero. Clinical quality remains
unassessed. Stop both terminals as above without publishing or running inference.

## Interpretation and access

| State | Meaning |
| --- | --- |
| Live snapshot | A successful point-in-time database read. The UTC time is recorded by the API after the query. Zero means a confirmed empty count. |
| Historical | Fixed evidence from the indicated experiment. |
| Disabled | Local form opt-in absent, different backend origin or protected route absent. |
| Unavailable | Failed request, timeout, database error or invalid response. No counts inferred. |
| Unobserved | No snapshot requested or no measurement source for that signal. |
| Access denied | The phrase was rejected. No snapshot is displayed. |

The [optional host](../app/backend/operations.py) adds
`GET /operations/overview` and `GET /operations/alerts/{page}` to the existing
app in that process. The ordinary FastAPI entry point and Compose services
omit both. The UI flag only controls
presentation. The API requires exactly one matching bearer on every read and
checks it before database access. The [client](../app/dashboard/operations.py)
sends the SHA-256-derived bearer only to the fixed loopback API, without
environment proxies or redirects. Treat the digest itself as a credential.
No credential is issued to the browser. The browser submits the phrase to
Streamlit over loopback HTTP. No application credential cache or persistent
login is used. Anyone with the phrase or bearer has access while this host runs.
There is no TLS, throttling, individual attribution or replay prevention.
Stopping the host and choosing a fresh phrase on restart rotates access.
This boundary is independent of staff onboarding and does not protect clinical
routes. Keep the workspace local.

One bounded SQL statement counts all retained alerts by enrichment state,
sums stored attempts and counts ingestion rejection rows separately. It can
scan both tables. Waiting combines pending and retry-pending. A processing
state does not confirm an active worker. Counts are independent of the
clinical history limit and span the entire configured database. No patient
fields, raw identifiers, advice, prompts, raw errors or record bodies enter the
[response contract](../app/operations.py). Broker lag, worker health and model internals remain unobserved.
Attempt history requires the explicit options below. No automatic probes run.

## Reading the explorer

Each authenticated page returns up to ten tracked records, highest database
ID first. The read checks one additional row to indicate more results. New
inserts between reads can shift page boundaries. A keyed digest of the internal
row ID gives each alert a short reference stable within this API process.
References rotate on restart. Do not join them to clinical IDs, benchmark cases
or independent logs. Expanding an item uses the authorized snapshot already
delivered to that browser. No further request or persistent login is needed.
Timestamps can be identifying in combination with other information. Keep
these views on the trusted synthetic host.

- **Legacy** rows lack workflow tracking and appear only in aggregate counts.
  The explorer never reconstructs missing events from historical advice.
- **Pending** awaits enrichment. **Processing** shows the stored lease deadline.
  The attempts field counts claims, including abandoned or reclaimed jobs.
- **Retry pending** shows the next scheduled time. The last stored error is
  restricted to approved categories. Missing patient context is generalized
  to context unavailable and unknown codes display as OTHER.
- **Failed** is terminal. The parent row has no failure timestamp. **Completed** shows
  when enrichment was saved. This does not measure or certify clinical quality.
- Event time comes from the source. The insertion timestamp on a migrated
  table can be timezone-naive and is labeled accordingly. Offset-aware values
  display in UTC. Event-to-save time includes independent clocks, queueing and
  any retries. The explorer never derives stage latency from these timestamps.

## Durable attempt correlation

**Off by default.** [Migration 007](../migrations/007_alert_enrichment_attempts.sql)
is a separate, additive PostgreSQL migration for the public clinical alert
schema from 001 or an equivalent fresh schema. It creates one table with a
foreign key to the alert and a primary key on alert ID and attempt number.
There is no backfill, automatic DDL, Compose change or ORM bootstrap change.
Migration execution, application activation and real model runs require
separate approval. Never reuse an application database for the checks below.

| Explicit option | Effect |
| --- | --- |
| Worker `--trace-attempts` | Check the table projection before constructing model clients. Abort startup on a missing table. Include trace writes in workflow transactions. |
| Operations API `--trace-attempts` | Read history only on authenticated explorer requests. A missing table produces an unavailable snapshot. Overview still works. |
| Either process `--trace-details` | Includes 007 in that process and requires both 008 tables. The worker checks both before model initialization. An authenticated detail read fails closed on missing schema. |
| Neither | Original workflow and snapshots with no attempt-table dependency. The timeline reports history reading disabled. |

These options belong to the [worker](../app/backend/enrichment_worker.py) and
[Operations host](../app/backend/operations.py) independently. Existing launcher
commands omit them. Use the same tracing mode for all workers on a queue.
A preflight read cannot establish write permissions or full constraint
compatibility. Before enabling writes, verify migration provenance, privileges,
[queue isolation](alert-persistence-foundation.md#writer-and-queue-isolation)
and retention. There is no automatic deletion. The foreign key restricts
deleting linked alerts. For these rehearsals, retention ends at owned teardown.

For the retained database, follow the separate [normal application activation
plan](operations-activation.md). It covers migration safeguards, Kafka offset
preservation, a finite simulator publication, traced enrichment and shutdown.

### What the timeline measures

1. The [store](../app/backend/services/enrichment_store.py) locks the candidate
   and increments the counter. The same transaction inserts an INCOMPLETE
   attempt with database claim time. No job is issued on an uncertain commit.
2. [Generation](../app/backend/services/alert_enrichment.py) tracks context
   lookup outcome and wraps each awaited retrieval and generation call with a
   monotonic nanosecond clock. Elapsed times include client waits and returned
   errors. Retrieval includes embedding/search work and counts returned
   documents before text assembly. EMPTY means there was no usable text.
   INVALID records a failed output check. Durations exclude prompt construction
   and separate validation. The UI renders milliseconds, including measured zero.
   No context duration, retrieval scores, token usage or quality scores are inferred.
3. [Finalization](../app/backend/services/attempts.py) follows the existing
   ownership lock and database expiry check. Under that lock it uses the
   persisted counter, final state and actual retry schedule. Successful attempts
   reuse the database enrichment time. Other finalizations record a database
   timestamp in the same transaction. These are statement times, not commit
   acknowledgments. A missing active attempt or failed write aborts the
   transaction. Never compensate or replay automatically after an uncertain commit.
4. Cancellation or process loss can leave only the claim. A tracing worker
   reclaiming or exhausting the lease marks such rows INTERRUPTED under the
   alert lock. No finish time, failure, duration or document count is invented.
   INCOMPLETE alone cannot distinguish active work from abandonment. A timeout
   handled by the worker may instead commit a retry or terminal failure.
5. Expand an alert to see up to the latest ten recorded attempts in ascending
   order from one SQL snapshot. Missing, partial and disabled history are
   distinct. The response omits internal IDs, lease tokens, patient and model
   content, raw exceptions and credentials. Missing patient context is grouped
   under context unavailable. Earlier alerts retain their original counts only.

### AI execution details

[008](../migrations/008_alert_attempt_details.sql) adds two tables without
changing 007. With explicit detail tracing the locked finalization writes
one `alert_attempt_details` row keyed by the persisted alert ID and attempt,
then zero to two `alert_retrieval_hits` keyed by that pair and rank. A failed
or short write rolls back the whole transition. Stale owners cannot finalize.
Abandoned attempts retain no speculative observations. A handled generation
failure can retain earlier retrieval hits. Old attempts have no details row.
Use [controlled activation](operations-activation.md#batch-2-controlled-activation)
before enabling either process. No automatic activation or schema detection.

- **Returned order.** [MedicalRAG](../app/backend/services/rag_service.py)
  calls `asimilarity_search_with_score` once with the original query, cosine
  strategy and k=2. It passes the same documents in returned order to the
  existing prompt, including ties. Rank is one-based. Distance is the raw
  finite value in [0, 2], lower means closer. Missing or invalid values
  stay unobserved. There is no relevance conversion, re-ranking or hybrid
  activation. Each reference is the first 128 bits of SHA-256 over the vector
  row UUID bytes. Missing or non-UUID IDs yield no reference. References
  can correlate the same chunk across attempts, so keep them protected.
- **Provider response.** One direct `OllamaLLM.agenerate([prompt])` call
  preserves first-generation text and permits a narrow projection of the
  final `done=true` packet. Only `llama3.2` and `llama3.2:latest` names are
  accepted. Other names and absent fields stay unobserved. The model name
  is self-reported. Neither the actual weights nor the query embedding
  identity are established. No additional model request, gateway or fallback.
- **Durations and counts.** Provider `total_duration`, `load_duration`,
  `prompt_eval_duration` and `eval_duration` are nanoseconds rendered as
  milliseconds, separate from monotonic worker elapsed times. Prompt and
  output counts come only from `prompt_eval_count` and `eval_count`.
  Nonnegative signed 64-bit integers only. Zero remains zero. No estimation
  from text, summation of missing components, scores or model throughput.
- **Protected reads.** The same authenticated, bounded statement joins
  details on both keys and orders hits by saved rank. The response rejects
  inconsistent counts, ranks, stage relationships and out-of-contract values.
  Disabled reads, absent details, empty retrieval and unobserved fields
  are distinct. No prompts, raw responses, source names, vectors, UUIDs,
  reasoning, provider context or patient content are collected as details.

## Disposable attempt verification

The [gated harness](../tests/integration/test_attempts_postgres.py) uses the
[existing fixture](../tests/integration/test_alert_migration.py), a new
loopback-only PG17 container and tmpfs database per invocation. It applies
001 to the synthetic legacy fixture, checks missing-table failure, then applies
002 and 007, verifies 007-only startup and missing-detail rejection, then
applies 008 and creates synthetic context tables. It exercises real store,
worker processing, context lookup and protected API code with scripted retrieval
and generation. It never starts Kafka, the normal clinical API or model clients.

**Before either procedure** obtain separate owner approval for that invocation,
including initialization and owned cleanup. Use a clean interactive shell from
the repository root with the retained Python 3.11 environment. Verify local
Linux Docker via the Unix socket, retained `pgvector/pgvector:pg17` image and
no context overrides. No pulls. Stop on unexpected ownership, state, timeout
or uncertain writes. Never print environment values. Use this shell function
for the two gated modes.

```sh
sentinel_attempt_demo() {
  local node
  case "$1" in
    verify) node=test_transactions ;;
    visual) node=test_visual ;;
    *) return 2 ;;
  esac
  env -i PATH="$PATH" HOME="$HOME" DOCKER_HOST=unix:///var/run/docker.sock \
    PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=1 SENTINEL_ATTEMPT_MODE="$1" \
    SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
    SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 \
    SENTINEL_RETRIEVAL_EVALUATION=0 SENTINEL_ANSWER_EVALUATION=0 \
    LANGSMITH_TRACING=false LANGSMITH_TRACING_V2=false LANGCHAIN_TRACING=false \
    LANGCHAIN_TRACING_V2=false LANGFUSE_TRACING_ENABLED=false OTEL_SDK_DISABLED=true \
    DO_NOT_TRACK=1 RAGAS_DO_NOT_TRACK=true STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    ../.sentinel-phase12-venv/bin/python -B -m pytest -q -p no:cacheprovider -s --tb=short \
    "tests/integration/test_attempts_postgres.py::$node"
}
```

### PostgreSQL gate

After approval run `sentinel_attempt_demo verify`. Expect one pass. Check
competing claims, forced insert and finalization failures with independent
rollback observations, stale completion after reclaim, persisted attempt budget,
retry schedule equality, completed timestamps, exhaustion and protected timeline
ordering. Require rollback of both trace tables and the alert transition on
forced second-hit rejection. Confirm the successful API read preserves
ordered hit distances and partial provider metadata. Require the fixture
cleanup confirmation and independently check that
the exact generated container is absent with `docker ps -a`. Retain the image.

The two claims in `rollback_checks` use `asyncio.gather`. One winner is
observable even if those calls serialize. Demonstrating lock overlap would
require a separate session holding the candidate row while another claims.

### Visual gate

After database verification and separate visual approval, verify loopback
ports 8000 and 8501 are free. In terminal 1 run `sentinel_attempt_demo visual`.
The harness seeds two synthetic alert workflows, then prompts for a new
temporary Operations phrase as described above. Wait for successful Uvicorn
binding. The listener requests shutdown after ten minutes.

In terminal 2 use the [Streamlit command](#clinical-dashboard-and-live-operations)
with `PYTHON_DOTENV_DISABLED=1` also set. Do not launch another API. Visit
[Operations](http://127.0.0.1:8501) → **Alert explorer**, submit the phrase
and confirm the scripted rehearsal banner. Only the Operations reads are
served by this fixture.

- Expand the completed alert. Expect EMPTY retrieval with zero documents,
  unobserved generation and a scheduled retry, followed by a successful
  two-document attempt with measured local retrieval and generation times.
  The distances 0.1 and 0.2, model label, five output tokens and provider
  duration are scripted. The missing prompt count must remain unobserved.
- Expand the failed alert. Expect an interrupted claim without stage or finish
  measurements. Exhaustion is recorded on the parent alert.
- Submit a wrong phrase and confirm prior rows disappear. Do not save the phrase.

Close the tab and stop Streamlit with Ctrl+C. Let the existing scripted
fixture finish via its timer. Signals to this embedded server can interrupt
pytest teardown. Prefer operator-controlled graceful shutdown for the normal
application, with a timeout only as a fallback. Verify both ports closed, the exact
owned container absent and fixture cleanup confirmed. Record manual results
separately. These timings describe test doubles and cannot establish real
retrieval or LLM performance.

### Real model gate

The [one-shot LAN Ollama runbook](ollama-attempt.md) has separate approval,
endpoint checks and a dedicated pytest node. It runs one traced worker attempt
against a fresh pgvector fixture. The explorer identifies this source only
after both model catalogs, all three POSTs and the stored result reconcile.
The scripted host and ordinary Operations host never set that marker.
The original real-model fixture exercises 007 only. It does not verify 008.
See the [owner-confirmed execution evidence](ollama-attempt.md#verified-result)
for the single verified timeline and its measurement boundaries.

## Offline verification

Use the [offline settings](../README.md#ci-and-local-verification) with the
eight gates disabled, staff and attempt mode unset, and dotenv and tracing off.
Run the following from the repository root.

```sh
bin=../.sentinel-phase12-venv/bin
"$bin/python" -B -m pytest -q -p no:cacheprovider --tb=short \
  tests/unit/test_attempts.py tests/unit/test_alert_explorer.py tests/unit/test_operations.py \
  tests/unit/test_enrichment_worker.py tests/unit/test_enrichment_store.py \
  tests/unit/test_alert_generation.py tests/unit/test_rag_cleanup.py tests/unit/test_model_gateway_legacy.py \
  tests/integration/test_attempts_postgres.py -rs
```

Expect two skips before fixture setup in this combined command. Offline SQL
compilation and transaction doubles cannot establish PostgreSQL concurrency.
