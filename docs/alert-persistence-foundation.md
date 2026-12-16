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

## Deployment and recovery

**Migration 001 has already been applied to the existing deployment. Do not rerun it.** Fresh databases use the updated SQLAlchemy metadata. For an unmigrated legacy deployment, follow this order.

1. Verify the target and reviewed SQL checksum. Confirm the integer primary key `id`, varchar `patient_id` and `status`, integer `heart_rate`, nullable text `ai_advice` and timezone-naive `timestamp`. Stop on workflow columns or conflicting object names.
2. Protect a custom-format PostgreSQL backup with owner-only permissions. Verify SHA-256, archive inventory and a full read-through. Rehearse restoration and migration in an isolated PostgreSQL 17 instance with `vector` and `uuid-ossp`. A restore with ownership and privileges omitted leaves role and grant recovery unverified.
3. Pause writers, check transactions and locks, then take and validate a fresh backup. Schedule a maintenance window. The migration requests an exclusive table lock with a five-second lock timeout.
4. Snapshot the six original columns in a session-local temporary table that survives commit. Apply the reviewed SQL once, respecting its transaction. Compare original values in both directions using `EXCEPT ALL`. Verify sequence state, constraints, indexes, counts and legacy defaults. Confirm persistence from a new connection before deploying readers that select the expanded mapping.
5. Deploy nullable-advice readers before enabling any future pending writer. If the outcome is uncertain, inspect committed state before considering recovery or retry.

Both historical comparisons returned zero differences during rehearsal and deployment. All 129 alerts remained `LEGACY`, with no queued jobs. The migrated table retains its timezone-naive timestamp and lacks the patient foreign key and severity check present in fresh ORM schemas.

## Regression and local observations

From the repository root, use the project Python environment. The integration suite requires Docker and the local `pgvector/pgvector:pg17` image. It uses synthetic records, a temporary loopback port and disposable memory-backed storage.

```sh
python -B -m pytest --capture=sys -p no:cacheprovider -q tests/unit
SENTINEL_TEST_PG17=1 python -B -m pytest -s -p no:cacheprovider -q tests/integration
```

At revision `350f4dc`, 37 unit tests and 31 PostgreSQL 17.8 integration tests passed with no failures or skips. Integration coverage includes legacy preservation, constraint enforcement, ORM round trips, fresh schema comparison, lock timeout and late-stage DDL rollback. Disposable container cleanup was verified.

A manual local smoke test confirmed FastAPI startup, Kafka connectivity, healthy RAG after warmup and historical rendering in both alert views. Cold inference took 10.512 seconds and warm inference approximately 0.412 seconds. These limited observations do not establish a latency distribution. The cold result exceeded the RAG health check's 10-second LLM timeout.

Shutdown completed in 136 ms. RAG cleanup now awaits `PGEngine.close()`, while the separate SQLAlchemy async engine retains `dispose()`. Normal Kafka task cancellation can still produce a misleading timeout warning.

## Outstanding work

Persist abnormal readings as `PENDING` before inference, decouple consumer startup from RAG availability, handle duplicate deliveries idempotently and commit Kafka offsets manually after durable handling. Implement enrichment workers with lease recovery, bounded retries and terminal failure handling. Address the cancellation warning during Kafka work. Stable identity and a unique constraint alone do not guarantee exactly-once processing.
