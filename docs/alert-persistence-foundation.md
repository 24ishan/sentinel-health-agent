# Alert persistence foundation

## What is implemented

FastAPI serves database routes independently of optional RAG initialization. It starts neither worker. Standalone ingestion stores abnormal events before enrichment. The independent enrichment worker uses the same row for its lease, attempts, retry schedule and advice. Both workers ran on local application infrastructure during [controlled activation](#controlled-activation-e6). See [controlled startup](../README.md#6-controlled-startup-and-shutdown).

### Event identity

The simulator assigns a UUID v4 when it constructs a reading. Repeated serialization of that reading preserves its UUID. Independently constructed readings get different UUIDs even when their measurements match. The JSON payload adds `event_id` and retains the existing fields, including the source timestamp. Kafka routing continues to use the patient key.

### Severity and enrichment

Clinical `status` describes the alert. `enrichment_status` describes the availability of AI advice. A critical alert remains critical if enrichment fails.

| Enrichment state | Meaning |
| --- | --- |
| `LEGACY` | Historical or transitional writer record, excluded from automatic enrichment |
| `PENDING` | Awaiting a first attempt |
| `PROCESSING` | Claimed under a lease |
| `RETRY_PENDING` | Waiting for a scheduled retry |
| `COMPLETED` | Advice and completion time recorded |
| `FAILED` | Terminal failure, excluded from automatic retries |

The database defaults to `LEGACY` and zero attempts so existing writers can omit workflow fields. Historical rows retain their original timestamps and advice. Migration 001 generates neither event IDs nor event times for them.

The history API permits null advice and exposes enrichment status, event identity, event time and completion time. Lease, retry and error details stay internal. Dashboard and chatbot readers preserve stored advice and show factual availability messages when it is missing.

### Database invariants

- An ordinary unique constraint on `event_id` allows multiple null legacy IDs. Every non-legacy row requires both a UUID and a timezone-aware `event_timestamp`.
- Checks restrict the six states and require nonnegative `enrichment_attempts`.
- Only `PROCESSING` permits and requires both `lease_token` and `lease_expires_at`. Only `RETRY_PENDING` permits and requires `next_retry_at`.
- `COMPLETED` requires `enriched_at` and advice containing a non-whitespace character. `last_error_code` is optional.

Three partial indexes support worker queries. The unique constraint supplies the event identity index.

| Index | Keys | State predicate |
| --- | --- | --- |
| `ix_clinical_alerts_pending` | `id` | `PENDING` |
| `ix_clinical_alerts_retry_due` | `next_retry_at, id` | `RETRY_PENDING` |
| `ix_clinical_alerts_expired_lease` | `lease_expires_at, id` | `PROCESSING` |

These checks enforce row validity. The enrichment store enforces transition ordering and verifies lease ownership.

## Phase 9.1B standalone ingestion

The ingestion worker uses `app/backend/services/alert_ingestion.py` for alert persistence. Durable rejection handling additionally requires the migration 002 schema.

### Deterministic validation

`validate_event(data)` accepts a decoded JSON object. It requires a UUID string in `event_id`, a nonblank string in `patient_id`, a positive integer `heart_rate` (excluding booleans and floats), and an ISO 8601 `timestamp` with a UTC offset. It preserves the source instant as UTC `event_timestamp`, separate from the row's insertion `timestamp`. Missing identities and times are never generated.

The following inclusive ranges are synthetic simulator rules, not clinical thresholds.

| Required status | Heart rate (BPM) |
| --- | --- |
| `NORMAL` | 60–99 |
| `WARNING` | 101–120 |
| `CRITICAL` | 121–160 |

Unknown statuses, mismatches and undefined values including 100 raise `InvalidEventError`, as do other malformed inputs. Fully validated normal readings return `None`. Abnormal readings return an immutable `AlertEvent`. SpO2 is intentionally excluded from validation, storage and replay comparison. A change to SpO2 alone cannot produce a conflict.

### Transaction and replay contract

`await ingest_event(data, session_factory)` validates before opening a transaction and returns an `IngestionOutcome`. The caller supplies the async session factory. No patient history, RAG retrieval or inference is involved.

| Outcome | Meaning |
| --- | --- |
| `IGNORED_NORMAL` | Valid normal reading, no transaction |
| `INVALID_EVENT` | Invalid input, or unknown patient with no existing event |
| `INSERTED` | New alert committed as `PENDING` |
| `DUPLICATE` | Existing UUID and matching immutable fields |
| `CONFLICT` | Existing UUID with different immutable fields |
| `DB_FAILURE` | Database or connection failure, uncertain commit, or unverifiable competing insert |

Within `session_factory.begin()`, a patient lookup uses `FOR KEY SHARE` to prevent deletion or key changes until transaction completion. This protects new inserts even on the migrated schema without a patient foreign key. If the patient is missing, the service still checks for a prior event to classify a replay.

For a known patient, the insert records identity, source time, patient, heart rate and severity with zero attempts and null advice, lease, retry, error and completion fields. PostgreSQL arbitrates competing writes with `ON CONFLICT (event_id) DO NOTHING RETURNING id`.

When no ID is returned, a separate lookup relies on PostgreSQL **READ COMMITTED** isolation to obtain a fresh snapshot after a competing transaction commits. It compares `patient_id`, `heart_rate`, `status` and `event_timestamp` by instant. Replay never overwrites a row or resets enrichment. Identical measurements under different UUIDs remain separate events.

Persistence outcomes become final only after transaction exit. A lost commit response can mean the row already exists. On `DB_FAILURE`, retry the original payload with the same UUID. Cancellation propagates without a success result.

## Phase 9.1C durable Kafka delivery

The standalone entry point is `python -m app.backend.ingestion_worker`. See [project state](PROJECT_STATE.md#immediate-roadmap) for current priorities and activation prerequisites.

The new path provides **at-least-once delivery with idempotent PostgreSQL persistence**. A PostgreSQL transaction can commit before Kafka records the next offset. An interruption between those operations can replay a durable record. There is no end-to-end exactly-once guarantee.

### Acknowledgment eligibility

In `app/backend/services/`, `kafka_delivery.py` dispatches raw records to `durable_kafka_consumer.handle_record`. The handler decodes UTF-8 and JSON, calls `ingest_event` for objects and returns eligibility. Only the coordinator commits offsets.

| Record or outcome | Action |
| --- | --- |
| Alert `INSERTED`, matching `DUPLICATE`, or `IGNORED_NORMAL` | Eligible to commit |
| Invalid encoding, malformed JSON, invalid event (including unknown patient), or event identity conflict | Require rejection `INSERTED` or matching rejection `DUPLICATE` before committing |
| Database failure on either path | Retry from the unresolved record without advancing past it |
| Conflicting rejection evidence or unsupported payload type | Block that partition for intervention |

`rejection_persistence.py` keys `ingestion_rejections` by source topic, partition and offset. Replay must match the sanitized error code, optional event UUID and SHA-256 fingerprint. The table excludes raw payloads. A tombstone uses a versioned marker and `INVALID_EVENT`. Literal marker bytes have the same fingerprint but yield `INVALID_ENCODING`, so substituting one for the other at the same position conflicts.

### Offsets and lifecycle

- A dedicated thread owns the Kafka client for group `sentinel-alert-ingestion-v1`. Auto-commit is disabled. Each manual commit specifies the eligible record's offset plus one for its partition, independent of the fetched position.
- With `auto_offset_reset="none"`, missing or out-of-range positions stop delivery. Before first startup, a separately authorized deployment operation must verify the cluster, topic and group, explicitly commit approved starting positions for every partition and independently read them back. The coordinator never bootstraps or silently resets offsets. Test initialization at zero applies only to verified empty disposable topics with no existing group offsets.
- Records run in order within each partition. Defaults allow four concurrent handlers and 32 buffered records across partitions. Pause/resume limits intake while work or commits are pending. Database retries rewind the unresolved suffix with jittered exponential backoff capped at 30 seconds. An uncertain Kafka commit retries the same next offset without rerunning the handler.
- Revocation cancels outstanding work. Assignment generations prevent stale completions from authorizing commits. On local reassignment the coordinator reconciles unresolved offsets with broker-confirmed progress and blocks mismatched replay. Replay metadata is process-local. Retention must cover outages and retries because a restarted process cannot reconstruct lost replay evidence.
- Graceful stop halts dispatch and drains in-flight work and eligible commits. Buffered successors remain for replay. Defaults are 30 seconds per handler, 2 seconds for cancellation cleanup and 5 seconds for shutdown. Exceeding cleanup deadlines fails closed. Python cannot forcibly terminate an uncooperative coroutine or interrupt an executing Kafka client operation.

## Phase 9.1D durable enrichment

The [standalone entry point](../app/backend/enrichment_worker.py) is `python -m app.backend.enrichment_worker`. Running it starts real processing against the configured database. Activation requires separate approval. Neither FastAPI nor the Kafka coordinator starts this process. It requires PostgreSQL, vector-store and Ollama configuration. Kafka settings are validated when Kafka callers request them. The worker neither reads Kafka offsets nor acknowledges messages.

### Optional attempt history

[Migration 007 and the Operations timeline](operations.md#durable-attempt-correlation)
are separately gated. The default worker never reads or writes the history table.
With tracing enabled, each confirmed claim has a matching attempt. A successful
lease-checked transition and its measurements commit together. A trace write
failure aborts the transaction. The retry budget still uses the locked alert
counter. Reclaim and exhaustion mark unfinished attempts interrupted without
supplying missing measurements. [Optional 008 details](operations.md#ai-execution-details)
use the same finalization transaction and locked counter. A rejected hit
rolls back advice, state, attempt completion and all details. Ingestion,
retrieval ranking and advice delivery are unchanged.

### Claims and ownership

[D1 persistence](../app/backend/services/enrichment_store.py) uses an independent session and short READ COMMITTED transaction for each operation. A claim selects one eligible row with `FOR UPDATE SKIP LOCKED`. Within each queue, rows are ordered by the corresponding partial index above. Each queue gets first preference once every three calls on the same store. This limits starvation locally, without providing global FIFO ordering or progress for continuously locked rows.

| Condition | Transition and durable effect |
| --- | --- |
| Pending, retry due or processing lease expired, with budget left | Claim as `PROCESSING`, increment attempts once, issue a fresh UUID v4 and fixed expiry, clear prior schedule, error and result |
| Valid owner, structurally valid advice | `COMPLETED` with advice and database completion time |
| Valid owner, retryable error below limit | `RETRY_PENDING` with a database-relative retry time and approved error code |
| Valid owner, permanent error or exhausted retry | `FAILED` with the error code |
| Eligible row already at limit, including an expired final attempt | Maintenance sets `FAILED` and `ATTEMPTS_EXHAUSTED` without another claim |

Only a confirmed claim commit returns a job. An expired reservation has already consumed one attempt, even when the process died before inference. Recovery consumes one more on a successful reclaim. Maintenance excludes future retries and active leases. Automatic processing excludes `LEGACY`, `COMPLETED` and `FAILED` throughout.

For completion, retry and failure, the store first acquires the owner row lock. A separate conditional update checks alert ID, `PROCESSING`, token and expiry strictly later than PostgreSQL `clock_timestamp()`. This checks elapsed time **after** any lock wait, even if the blocker never changed the tuple. An empty `RETURNING` result means ownership was lost. Discard that result. All three transitions clear both lease fields. Only a retry retains a schedule. The original event ID, event time, insertion timestamp, patient, heart rate and severity never change.

A timeout or lost commit response can leave the database change committed. The worker does not infer rollback, generate from an uncertain claim, compensate with a failure write or immediately replay uncertain inference. Later claims follow durable eligibility. Ingestion replay remains idempotent. Processing is at least once with bounded attempts and fenced database effects. **LLM calls can repeat**, including when a lease expires while a remote request is still executing.

### Advice and worker lifecycle

[D2 generation](../app/backend/services/alert_enrichment.py) reads the current patient and optional medical history in one outer join per attempt. It closes the patient session before vector retrieval or inference. The vector store uses a separate pool. Missing history fields are explicitly unknown. A missing patient is permanent (`PATIENT_MISSING`), possible on the migrated table without a patient foreign key. A failed lookup returns `CONTEXT_UNAVAILABLE`. Missing or failed retrieval returns `RETRIEVAL_FAILED` and skips inference.

The existing patient-aware prompt uses retrieved guidelines and current context. The new path makes at most one model invocation per attempt. Inference failures, recognized timeouts and invalid responses use `INFERENCE_FAILED`, `TIMEOUT` and `INVALID_ADVICE`. Blank, non-string, NUL-containing and invalid UTF-8 text are rejected. Structural acceptance establishes neither clinical accuracy nor safety or grounding.

With [optional model gateway composition](model-gateway.md#legacy-runtime-composition),
the same generation deadline covers patient context, implicit query embedding,
retrieval and inference. Each model operation permits one gateway attempt.
The durable worker still owns retry scheduling, lease checks and finalization.
Its existing RAG close budget bounds the wait for local cleanup. A timeout
reports failure even if provider work continues. Default worker startup is unchanged.

[D3 orchestration](../app/backend/services/enrichment_worker.py) initializes one RAG instance before claiming. Recognized transient setup failures retry on that instance after 1, 2, 4 and successively longer delays capped at 30 seconds. Unexpected errors stop the process with a sanitized failure. Each slot claims only when free and finishes generation and finalization before another claim. A separate serial maintenance task runs even when all slots are busy.

| Provisional setting | Default and behavior |
| --- | --- |
| Slots and attempts | 2 concurrent jobs per process, 5 claims per alert |
| Fixed lease and generation deadline | 180 s lease without renewal, 90 s total for context, retrieval and inference. Deadline expiry routes to retry with `TIMEOUT` |
| Store, initialization and close budgets | 15 s per store call including checkout, 30 s per vector initialization, 15 s per resource close. Lease must cover generation plus two store budgets and 5 s of margin |
| Polling and maintenance | Idle wait 0.9–1.1 s, database failure cooldown 1–10 s. Sweep up to 100 rows, then wait 10 s |
| Retry | Multiply 15 s by two for each attempt after the first, cap at 300 s, then jitter within 80–100% of that value. The store applies the persisted attempt limit |
| Graceful drain | 30 s before cancelling remaining tasks |

On supported loops SIGINT and SIGTERM stop intake and interrupt idle waits. A claim confirmed during shutdown can remain leased without starting generation. Active tasks drain, then outstanding tasks are cancelled and joined before closing RAG and disposing the application SQLAlchemy engine. No unconditional lease reset occurs. An unfinished reservation becomes eligible at expiry. External cancellation propagates. Cleanup depends on cooperative dependencies and may exceed the nominal budget. Cancelling locally does not guarantee remote Ollama computation has stopped.

Worker events report state and maintenance counts without patient identifiers, prompt text, advice or raw exceptions. Third-party client logging, tracing settings and legacy error paths still require deployment review. Validate concurrency, latency margins and recovery behavior with the intended models before wider deployment.

## Standalone synthetic advice review

[AdviceReview](../app/backend/services/advice_review.py) controls access to synthetic advice in one process on one event loop. It owns no clinical alert, database transaction, generation job or lease. The existing worker still writes structurally valid advice directly through `EnrichmentStore.complete()`. No application reader or writer uses the gate. An abnormal alert and its severity must remain available to authorized readers independently of generation, review and release.

### Host and authorization boundary

Use one shared gate for the lifetime of the synthetic exercise. The trusted host supplies a monotonic clock and an async authorization function. Only the host may submit, replace or cancel candidates or query their state. Keep these operations outside model tools and untrusted requests.

- Construct a `Target` from the exact alert ID, event UUID, organization and patient. The host must verify their association. Submit a `GeneratedAdvice` with a finite future deadline in the clock's units. Admission requires an actual nonblank string without NUL that encodes strictly as UTF-8. No normalization occurs.
- Submission returns a frozen `CandidateRef` binding the target, generated UUID and version. Replacing an existing candidate requires the current reference in `replaces`. The gate checks the alert/event association and target, increments the version and creates a fresh UUID even for identical content.
- The host independently authenticates each caller. Authorization receives a revalidated `EstablishedIdentity`, the specific `Operation` and the reference, never the advice. Require independent grants for inspection, approval, rejection and ordinary reading. Patient access alone grants no review rights. Only literal True permits the requested operation. Invalid results, denial and operational failures yield generic `ReviewUnavailable`. Cancellation propagates.
- `inspect` returns pending text to an authorized reviewer. `decide` takes only the identity, reference and APPROVE or REJECT operation. It reauthorizes independently of any earlier inspection and accepts no replacement text. The host must present the exact candidate to the human. The gate cannot prove human attention or clinical correctness.

### Transitions and release

A PENDING candidate may become RELEASED by approval, REJECTED by rejection, CANCELLED by the host, SUPERSEDED by replacement or EXPIRED at or after its deadline. Expiration is evaluated on access, without a timer. It governs pending review only. Approval and release are one locked transition. Duplicate or competing decisions cannot repeat it.

Authorization runs outside the lock. After each authorization await, a locked check verifies the full current reference, required state and pending deadline before disclosure or mutation. No lock spans a human decision. External revocation can still race the local check. A cancelled caller cannot undo a transition already made.

Each ordinary `read` requires fresh authorization and returns only the exact stored text of the current RELEASED candidate. Replacement immediately removes access to prior content, including a prior release. Its historical state remains RELEASED. There is no fallback if the replacement is rejected. This conservative rule is limited to the synthetic exercise.

### Privacy and integration limits

The gate drops its text reference when a candidate is rejected, cancelled, expired or replaced. This cannot erase copies already returned. References and states, including sensitive target identifiers, remain in memory for the gate lifetime. Default representations omit target and advice details. Do not log or serialize private inputs, results or references.

Local ordering does not establish durable replay protection, restart recovery, multi-process coordination or database publication. Integration requires separately reviewed private candidate persistence and access controls, a fenced generation handoff that releases the lease before human review, queue and schema compatibility, authoritative reviewer permissions and entitlement fencing, atomic durable release and reconciliation after lost acknowledgments. Migration 001 requires advice for COMPLETED. Never put pending text in consumer-visible `ai_advice`. Address history, dashboard, chatbot, legacy writer and direct response paths, including historical advice. Lifecycle audit delivery, diagnostic privacy, retention and clinical correctness remain open. Turn audit metadata does not record review decisions.

The [offline review tests](../tests/unit/test_advice_review.py) use synthetic authority, clock and coordinated tasks. Run from the repository root.

```sh
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 ../.sentinel-phase12-venv/bin/python -m pytest -q tests/unit/test_advice_review.py tests/unit/test_alert_generation.py tests/unit/test_alert_readers.py tests/unit/test_enrichment_worker.py --tb=short -ra
```

## Deployment and recovery

**[Migration 002](../migrations/002_ingestion_rejections.sql) was applied once to the existing local database in E6B. Do not rerun it.** An independent application-user connection verified eight columns, the primary key, source-position uniqueness, five validated checks, table and sequence privileges and zero initial rows. Fresh ORM schemas already include this table.

The pre-002 custom dump and checksum were created with mode 0600. SHA-256 verification and `pg_restore --list` passed. Both pre-001 archives were retained. A full restore rehearsal of the pre-002 archive remains outstanding.

### Writer and queue isolation

Before activation, verify no older FastAPI deployment, standalone legacy consumer or other writer can still run the `KafkaConsumerService` → `ProcessAlerts` path against the target. Check restart policies as well as running instances. Keep enrichment stopped until the pending-alert checks are complete.

The worker scans the configured alerts table across all patients and topics. Claims and maintenance can touch `PENDING`, due `RETRY_PENDING` and expired `PROCESSING` rows. Future retries and current leases may become eligible during the run. Verify that every row in these three states belongs to the approved synthetic workload and exclude unrelated writers and workers. If isolation is uncertain, leave enrichment stopped. Preserve existing rows, the knowledge base and backups.

### Migration 001 (alert enrichment)

**Migration 001 has already been applied to the existing deployment. Do not rerun it.** Fresh databases use the updated SQLAlchemy metadata. For an unmigrated legacy deployment, follow this order.

1. Verify the target and reviewed SQL checksum. Confirm the integer primary key `id`, varchar `patient_id` and `status`, integer `heart_rate`, nullable text `ai_advice` and timezone-naive `timestamp`. Stop on workflow columns or conflicting object names.
2. Protect a custom-format PostgreSQL backup with owner-only permissions. Verify SHA-256, archive inventory and a full read-through. Rehearse restoration and migration in an isolated PostgreSQL 17 instance with `vector` and `uuid-ossp`. A restore with ownership and privileges omitted leaves role and grant recovery unverified.
3. Pause writers, check transactions and locks, then take and validate a fresh backup. Schedule a maintenance window. The migration requests an exclusive table lock with a five-second lock timeout.
4. Snapshot the six original columns in a session-local temporary table that survives commit. Apply the reviewed SQL once, respecting its transaction. Compare original values in both directions using `EXCEPT ALL`. Verify sequence state, constraints, indexes, counts and legacy defaults. Confirm persistence from a new connection before deploying readers that select the expanded mapping.
5. Deploy nullable-advice readers before enabling any future pending writer. If the outcome is uncertain, inspect committed state before considering recovery or retry.

Both historical comparisons returned zero differences during rehearsal and deployment. All 129 alerts remained `LEGACY`, with no queued jobs. The migrated table retains its timezone-naive timestamp and lacks the patient foreign key and severity check present in fresh ORM schemas.

## Regression and local observations

### Controlled activation E6

On 18 December 2026 the feature branch at `4ec48cc` ran against local PostgreSQL and Kafka with synthetic data. E6A confirmed all 129 existing alerts were `LEGACY` and the enrichment queue was empty. E6B verified both migration schemas and prepared a separate topic. Historical data and `vitals_stream` were retained.

| Kafka setting | Verified value |
|---|---|
| Bootstrap and cluster ID | `localhost:9092`, `5L6g3nShT-eMCtK--X86sw` |
| Topic | `sentinel-vitals-controlled-20261218-e6-4ec48cc`, partition 0 only, replication factor 1 |
| Group | `sentinel-alert-ingestion-v1`, initially inactive with no committed position on this partition |
| Initialization | Verified beginning and end 0, previewed and committed 0 for the empty partition, then independently read it back |
| Shutdown | No members, committed 4, end 4, lag 0. Preserve this position on restart |

**E6C — ingestion outcome.** After registration of one new synthetic patient and history, a single ingestion member held partition 0 at position 0. Enrichment was stopped. At the subsequent pre-publication check the four expected records already existed and the committed position was 4. The original producer execution was neither observed nor independently attributed. No second demo was run. A group-free reader with commits disabled matched the following records to database and API state.

| Offset | Record | Result |
|---|---|---|
| 0 | Normal, 75 BPM | No alert for its UUID |
| 1 | Critical, 135 BPM | Alert 130 visible as `PENDING` with null advice and zero attempts |
| 2 | Byte-identical critical replay | Same event UUID, one alert total for that event |
| 3 | Missing required fields | One `INVALID_EVENT` rejection with matching source coordinates and SHA-256 fingerprint |

This confirms final state. The [disposable lock-contention scenario](#phase-91e5b-verification) supplied the separate evidence for persistence before acknowledgment.

**E6D — live enrichment.** Alert 130 was the sole eligible job. The worker used real retrieval and Ollama with `nomic-embed-text` and `llama3.2`. An independent observer saw `PENDING → PROCESSING → COMPLETED`, one attempt, a 180-second lease and cleared ownership on completion. The alert ID, event UUID, timestamps of the original reading and insertion, severity and measurement stayed unchanged. The API returned the same 189-character response as PostgreSQL. The 27.108 seconds from claim confirmation to finalization included context lookup, retrieval, generation and persistence. This single observation does not measure inference alone or establish a benchmark.

**E6E — dashboard and shutdown.** In Chrome, the Streamlit Alert History page showed the selected synthetic patient, one critical alert at 135 BPM and the expanded `COMPLETED` response. The model declined to provide medical advice. Structural validation accepted the text. No clinical quality or safety assessment was performed. The single-reading heart-rate chart appeared blank even though the summary and detail showed the value.

Enrichment drained and exited 0 in E6D. Streamlit, ingestion and FastAPI then received SIGINT in that order and each exited 0. Ingestion returned successfully through its drain and disposal path. No group members, application listeners or other database clients remained. Docker services and remote Ollama stayed available. Final counts were 2 patients, 2 histories, 130 alerts (129 `LEGACY`, 1 `COMPLETED`), 1 rejection, 473 embeddings and no queued jobs. Fingerprints of the historical alerts, knowledge rows and rejection matched the pre-enrichment observations.

### Phase 9.1E.5B verification

One approved local run on `f7b55ee` plus the [assembled scenario](../tests/integration/test_controlled_activation.py) passed in **7.23 seconds** (1 passed, 0 failed, 0 skipped). The existing opt-in fixtures used local images only, PostgreSQL 17.8 with a fresh ORM schema and Kafka 3.7.1 with one new partition. Both verified container and tmpfs cleanup.

```sh
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=1 python -m pytest -qs --tb=short --show-capture=no tests/integration/test_controlled_activation.py::test_controlled_activation
```

FastAPI lifespan and standalone ingestion ran without AI settings. Enrichment stayed stopped during the simulator demo. Independent Kafka and PostgreSQL observers checked the next committed offset and visible rows. PostgreSQL lock waits established when each insert was unresolved.

| Checkpoint | Next offset | Observed result |
|---|---:|---|
| Empty partition | 0 | Explicit initialization and readback |
| Critical insert blocked | 1 | Normal handled, zero visible alerts |
| Rejection insert blocked | 3 | Critical and identical replay produced one pending alert, zero visible rejections |
| Demo complete | 4 | One `INVALID_EVENT` rejection at offset 3, one `PENDING` alert visible through `/history` without advice |
| Fresh coordinator | 5 | Only the normal probe queued at offset 4 during shutdown was handled |
| Enrichment and shutdown | 5 | Same alert ID and event UUID, one attempt, `COMPLETED` and synthetic advice visible through `/history`. Rejection unchanged |

The test ran both worker entry coroutines with separate pools and used in-process ASGI requests. It checked graceful drains, coordinator quiescence, pool disposal and mock closure. Retrieval and generation were deterministic mocks. This run did not exercise OS process signals, a deployed HTTP listener, a migrated database, live Ollama or the application knowledge base.

### Phase 9.1D verification

Local runs on `dcaa74b` plus D4 changes used the project Python environment, PostgreSQL 17.8 and the existing disposable fixtures. Run from the repository root with the local Docker images listed below. Only run integration commands against the approved disposable infrastructure.

```sh
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 python -m pytest -q tests/unit --tb=short -ra
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 python -m pytest -qs --tb=short --show-capture=no -ra \
  tests/integration/test_alert_migration.py tests/integration/test_alert_ingestion_postgres.py \
  tests/integration/test_rejection_postgres.py tests/integration/test_enrichment_store_postgres.py \
  tests/integration/test_enrichment_pipeline.py
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=1 python -m pytest -qs --tb=short --show-capture=no -ra \
  tests/integration/test_kafka_delivery_integration.py tests/integration/test_kafka_delivery_recovery.py
```

| Final local suite | Passed | Failed | Skipped |
| --- | ---: | ---: | ---: |
| Offline unit | 332 | 0 | 0 |
| Disposable PostgreSQL, including 20 combined worker cases | 112 | 0 | 0 |
| Disposable Kafka delivery and recovery | 19 | 0 | 0 |
| Total | 463 | 0 | 0 |

- **Combined evidence.** Ten cases each used fresh ORM tables and the disposable legacy baseline with migrations 001 and 002. Independent observers verified committed pending rows, replay, immutable fields, retries, exhaustion, patient key behavior, exclusive claims by two workers, maintenance at full capacity, cancellation, cleanup and stale-owner rejection. The four migrated legacy alerts stayed unchanged.
- **Fault boundaries.** Tests forced due times and expiry in the fixture and simulated lost acknowledgments after genuine commits. No inference followed an uncertain claim and no compensating update followed an uncertain completion. Abrupt process death and transport-level response loss were not exercised.
- **Vector lifecycle.** The installed PGVectorStore checks table columns through PGEngine on its background event loop. An intentionally absent fixture table caused a schema error. After provisioning synthetic vectors, an explicit retry on the same instance retrieved a guideline with fake embeddings and passed it to a fake LLM. The observer saw the tagged vector pool connection close after `PGEngine.close()`. A missing table requires intervention. The worker automatically retries recognized transient initialization failures only.
- **Isolation.** Configuration tests exercised the existing lifespan function with synthetic settings and mocked FastAPI, Kafka, database and RAG resources. The Kafka regressions ran separately from the combined worker tests. All disposable containers and tmpfs cleanup were verified. The tests used only generated Kafka topics and disposable databases. They did not contact a live model, load the medical PDF or use the application knowledge base. These results do not establish hosted CI or production readiness.

### Phase 9.1C verification

Run from the repository root in the project Python environment. Integration tests require Docker and local images `pgvector/pgvector:pg17` and, for Kafka tests, `apache/kafka:3.7.1`. Kafka tests require both opt-in flags. Fixtures use synthetic data, generated resource names, loopback ports and disposable tmpfs storage. They verify ownership and cleanup independently of the application Compose stack.

```sh
python -m pytest -q tests/unit
SENTINEL_TEST_PG17=1 python -m pytest -qs --tb=short --show-capture=no \
  tests/integration/test_alert_migration.py \
  tests/integration/test_alert_ingestion_postgres.py \
  tests/integration/test_rejection_postgres.py
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=1 python -m pytest -qs --tb=short --show-capture=no \
  tests/integration/test_kafka_delivery_integration.py \
  tests/integration/test_kafka_delivery_recovery.py
```

Final runs totaled **302 passed, 0 failed, 0 skipped** across separate commands (221 unit, 62 PostgreSQL integration, 10 Kafka delivery and 9 Kafka recovery).

- **Real infrastructure.** Independent PostgreSQL and Kafka observers verified durable rows and committed offsets. Coverage included duplicate replay, rejection handling, permission denial and recovery, missing offsets, log truncation, actual group ownership transfer, bounded buffering, pause/resume and graceful shutdown.
- **Controlled scenarios.** Tests seeded tombstone evidence at a marker record's position, cancelled a coordinator after persistence and before acknowledgment, and simulated a lost response after a genuine successful broker commit. Synchronization gates controlled timing during the real rebalance.
- **Limits.** Genuine network response loss, abrupt process crashes and legitimate numerical gaps between delivered offsets remain unverified on real infrastructure. Log truncation tested an out-of-range position only.

### Historical Phase 9.1A observations

At revision `350f4dc`, 37 unit tests and 31 PostgreSQL 17.8 integration tests passed with no failures or skips. Integration coverage includes legacy preservation, constraint enforcement, ORM round trips, fresh schema comparison, lock timeout and late-stage DDL rollback. Disposable container cleanup was verified.

A manual local smoke test confirmed FastAPI startup, Kafka connectivity, healthy RAG after warmup and historical rendering in both alert views. Cold inference took 10.512 seconds and warm inference approximately 0.412 seconds. These limited observations do not establish a latency distribution. The cold result exceeded the RAG health check's 10-second LLM timeout.

Shutdown completed in 136 ms. RAG cleanup now awaits `PGEngine.close()`, while the separate SQLAlchemy async engine retains `dispose()`. Normal Kafka task cancellation can still produce a misleading timeout warning.

### Phase 9.1B verification at `7b5abac`

The unit suite passed 108 tests. The PostgreSQL 17.8 suite passed 47 tests, including 16 ingestion tests, with no failures or skips in the final runs. On both fresh ORM and migrated legacy schemas, synchronized independent sessions confirmed four READ COMMITTED contention scenarios via `pg_blocking_pids()`. Identical races yielded one insert and one duplicate. Conflicting races yielded one insert and one conflict. An independent observer confirmed one committed row per race. A division-by-zero error after insertion rolled back the write, leaving zero new rows before a successful retry.

The fixture verifies container ownership by ID, generated name and label, checks the random loopback port and verifies tmpfs-only storage before connecting. It uses generated credentials and disposable databases. Migration 001 runs only on disposable legacy test cases. Cleanup verifies ownership before removal and confirms the container is gone.

An initial combined run crashed in asyncpg. Narrowing the fixture's module-cache patch to the synthetic configuration entry avoided reloading native dependencies between suites. The full rerun passed.

## Targeted diagnostic privacy

Phase 12.5C limits the following application log records. Existing severity levels and functional response contracts remain unchanged.

- [Patient routes](../app/backend/routers/patients.py) report registration, update and medical history operations without names or identifiers. [Chat session clearing](../app/backend/routers/chatbot.py) omits the session ID. The [chat graph](../app/backend/agent/chatbot_graph.py) reports compilation, receipt of a response and the number of proposed calls without model identity, patient IDs, response excerpts or proposed names.
- [MedicalRAG](../app/backend/services/rag_service.py) reports range warnings, empty retrieval, generation and failure categories without measurements or raw errors. The approved Phase 12.5C extension covers the three [retry decorator](../app/utils/retry.py) diagnostics for retryable failures, exhausted attempts and non-retriable failures. They retain operation names, attempts and delay information where applicable while excluding exception details and tracebacks.
- [Legacy processing](../app/backend/services/process_alerts.py) reports context, inference, validation and persistence outcomes without payload values or exception details. The [legacy consumer](../app/backend/services/kafka_consumer.py) omits topic names, raw errors and tracebacks during connection, polling, processing and close. Retry and processed counts remain visible.

The [diagnostic tests](../tests/unit/test_diagnostic_privacy.py) check synthetic markers, record arguments and traceback fields at DEBUG and above. They call handlers directly with injected dependencies. Both decorated methods, `MedicalRAG._call_ollama_llm` and `MedicalRAG._call_ollama_embeddings`, exercise exhaustion, immediate propagation, recovery with deterministic backoff and jitter, and cancellation during calls and delays. The tests also follow failures through `get_clinical_advice` and `ProcessAlerts.process_critical_alert` with mocked clients. They establish neither anonymization nor comprehensive privacy compliance.

Patient error responses can still echo identifiers. Chat and history responses can contain patient data, session IDs, advice and tool names. Legacy processing still returns advice and raw error strings in some results. Callers must avoid logging these objects or propagated exceptions. Access logs, third-party libraries, tracing, SQL parameters, historical records, access control, retention and disclosure policies require separate review. Diagnostics do not provide durable security auditing or accountability. The enrichment worker still bypasses human review.

## Operational follow-up

The legacy consumer's misleading shutdown warning remains unresolved. See [targeted diagnostic privacy](#targeted-diagnostic-privacy) for the scope of local logging changes and remaining exposure. See [project state](PROJECT_STATE.md) for current priorities.
