# Alert persistence foundation

## What is implemented

Sentinel currently retrieves clinical context and generates advice before committing a warning or critical alert. If retrieval or inference fails, the reading can go unrecorded. FastAPI also initializes retrieval-augmented generation (RAG) before starting the Kafka consumer, so an initialization failure can prevent ingestion.

The foundation gives each reading a stable identity and prepares PostgreSQL to track enrichment on the alert row. **The current writer still waits for enrichment before saving.**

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

Three partial indexes support future worker queries. The unique constraint supplies the event identity index.

| Index | Keys | State predicate |
| --- | --- | --- |
| `ix_clinical_alerts_pending` | `id` | `PENDING` |
| `ix_clinical_alerts_retry_due` | `next_retry_at, id` | `RETRY_PENDING` |
| `ix_clinical_alerts_expired_lease` | `lease_expires_at, id` | `PROCESSING` |

These checks enforce row validity. Future workers must enforce transition ordering and verify lease ownership.

## Phase 9.1B standalone ingestion

**The standalone ingestion service is tested but is not connected to the live Kafka pipeline.** The live consumer still calls the enrichment-first writer. The new service in `app/backend/services/alert_ingestion.py` uses the existing Phase 9.1A schema without schema changes or additional migrations.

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

**The new coordinator remains inactive.** FastAPI still uses the enrichment-first consumer. Activation requires Phase 9.1D enrichment workers and an explicitly approved Phase 9.1E cutover.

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

## Deployment and recovery

**[Migration 002](../migrations/002_ingestion_rejections.sql) has not been applied to the existing application database.** It creates the rejection table and constraints. Verify this schema before cutover. Fresh ORM schemas already include it. The planned cutover uses a fresh synthetic dataset and Kafka topic.

### Migration 001 (alert enrichment)

**Migration 001 has already been applied to the existing deployment. Do not rerun it.** Fresh databases use the updated SQLAlchemy metadata. For an unmigrated legacy deployment, follow this order.

1. Verify the target and reviewed SQL checksum. Confirm the integer primary key `id`, varchar `patient_id` and `status`, integer `heart_rate`, nullable text `ai_advice` and timezone-naive `timestamp`. Stop on workflow columns or conflicting object names.
2. Protect a custom-format PostgreSQL backup with owner-only permissions. Verify SHA-256, archive inventory and a full read-through. Rehearse restoration and migration in an isolated PostgreSQL 17 instance with `vector` and `uuid-ossp`. A restore with ownership and privileges omitted leaves role and grant recovery unverified.
3. Pause writers, check transactions and locks, then take and validate a fresh backup. Schedule a maintenance window. The migration requests an exclusive table lock with a five-second lock timeout.
4. Snapshot the six original columns in a session-local temporary table that survives commit. Apply the reviewed SQL once, respecting its transaction. Compare original values in both directions using `EXCEPT ALL`. Verify sequence state, constraints, indexes, counts and legacy defaults. Confirm persistence from a new connection before deploying readers that select the expanded mapping.
5. Deploy nullable-advice readers before enabling any future pending writer. If the outcome is uncertain, inspect committed state before considering recovery or retry.

Both historical comparisons returned zero differences during rehearsal and deployment. All 129 alerts remained `LEGACY`, with no queued jobs. The migrated table retains its timezone-naive timestamp and lacks the patient foreign key and severity check present in fresh ORM schemas.

## Regression and local observations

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

## Outstanding work

- Complete the controlled cutover after worker readiness and address the live consumer shutdown warning.
- Add sanitized error logging that excludes raw payloads, patient details and credentials.
- Allow ingestion to start independently of RAG and Ollama configuration and availability.
- Implement independent enrichment workers with lease recovery, bounded retries and terminal failure handling.
