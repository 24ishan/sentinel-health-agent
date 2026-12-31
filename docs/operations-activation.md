# Durable tracing through the normal application

**[Batch 1 and Gates 2A and 2B](operations-batch1.md) complete.** Migration
007 is installed and the new topic was initialized at offset 0. The
[application and ingestion launch](#launch-readiness-record) was verified.
[One finite publication](#controlled-publication-result) was approved
and reconciled. The [one approved inference](#normal-enrichment-result)
completed. Do not repeat Batch 1. The [Batch 2 procedure](#batch-2-controlled-activation) is also complete.
Migration 008 is installed. Preserve the saved position of 8 and verify
continuity before any separately approved future run. Do not replay either batch.
Use the existing host workflow on the reviewed feature branch.
The [disposable result](ollama-attempt.md#verified-result) exercised one worker
slot with a custom backend. Here the path is the finite simulator → Kafka →
[ingestion](../app/backend/ingestion_worker.py) → committed alert →
[enrichment](../app/backend/enrichment_worker.py) with
[MedicalRAG](../app/backend/services/rag_service.py) → protected Operations
reads. The ordinary API and Compose demo do not enable attempt reads.
No new harness is required.

## Decisions before execution

Obtain approval in stages. Stop at the first discrepancy or uncertain result.

1. **Inspection and backup.** Confirm the exact retained synthetic database,
   cluster, topic, existing patient and approved guideline corpus. Authorize
   read-only checks, any necessary infrastructure start, writer pause and
   protected backup. No raw records, credentials or prompts in the report.
2. **Schema.** Completed on the retained target. Preserve the existing 007
   table and verify its state before application launch.
3. **Application and ingestion.** Approve the loopback API with protected
   trace reads, Streamlit and one consumer, including graceful shutdown.
   Verify the baseline and group assignment. Stop before publication.
4. **Publication.** Separately approve one four-record send for the confirmed
   synthetic case and bounded read-only reconciliation of those four offsets.
   Confirm the [LAN preflight](ollama-attempt.md#owner-preflight) and model
   availability first to avoid stranding a pending alert. The run advances
   offsets and leaves records subject to Kafka retention plus a durable alert
   and rejection. Do not run generation or query embedding at this stage.
5. **Inference.** After pending-state reconciliation, approve one traced
   worker with one allowed claim per alert and the current LAN destination.
   The synthetic profile, optional history and retrieved text go to that
   server. The worker saves structurally valid advice directly without a
   review gate. The new trace also persists. Fixture approval does not carry over.
   Require explicit acceptance of the legacy embedding provenance gap and
   the normal worker's model-call limits described in step E.

## Launch readiness record

On 29 December 2026 before startup, the saved topic ID matched Gate 2B.
Partition 0 was healthy and empty, committed offset and lag were zero, and
there were no group members. Both local ports were free and no matching
application processes were observed. The retained database showed 130 alerts
(129 legacy and one completed), one prior claim, one historical rejection,
zero queued jobs, zero new-topic rejections and zero 007 rows. The E6 alert
still resolved to exactly one registered synthetic patient with history.
These are point-in-time observations. For the full original data and sequence
comparison see [Gate 2B](operations-batch1.md#gate-2b-new-topic-and-initial-offset).

**First interactive API start, 29 December 2026.** The owner approved the
application and ingestion stage. The API terminal exited with code 1.
Neither port 8000 nor 8501 had a listener afterward. The launcher reached
`--help` and a network-disabled diagnostic reached route setup using a
synthetic phrase and mocked Uvicorn. The actual terminal error was unavailable
to the agent. No successful API startup or browser check was established.
Streamlit, ingestion, publication and enrichment were held.

**Approved retry and activation, 29 December 2026.** The owner attributed
the first failure to input and confirmed startup on retry. The listener
matched the repository's Operations entry point with `--trace-attempts`.
API-side RAG was disabled. The following checks passed at activation.

| Check | Result |
| --- | --- |
| Loopback API, port 8000 | `/health` returned 200 with API and database ready |
| Operations access boundary | Both overview and tracked alerts returned 403 without authorization |
| Loopback Streamlit, port 8501 | `/_stcore/health` returned `ok` |
| Retained target before ingestion | 130 alerts, 129 legacy, one completed, one rejection and zero 007 rows |
| Kafka before ingestion | Recorded cluster and new topic IDs matched, earliest and end 0, group inactive at committed 0 |
| Kafka after assignment | One ingestion process and one member assigned partition 0. Committed 0, end 0, lag 0 |

The owner confirmed the credentialed baseline in Overview and Alert explorer.
There was one prior claim, no waiting work and one tracked completed alert
without a recorded timeline. No simulator or enrichment process ran as part
of the launch.

## Controlled publication result

On 29 December 2026 the owner confirmed both current LAN model pins and
capacity and approved one finite publication for the existing E6 synthetic
case. The cluster, new topic ID, sole assignment and empty partition were
rechecked. The existing simulator ran once in demo mode. It confirmed four
broker acknowledgments and closed. A bounded reader with no group or commits
checked only offsets 0–3 against a read-only database snapshot.

| Partition 0 offsets | Verified outcome |
| --- | --- |
| 0 | Normal event UUID had no alert |
| 1 and 2 | Identical abnormal bytes, key and UUID. Exactly one matching PENDING alert with zero claims, no lease, no advice and no retry |
| 3 | One INVALID_EVENT rejection with matching source coordinates and payload SHA-256 |

The ingestion worker drained on SIGINT and exited 0. Before and after shutdown,
committed offset and log end were 4 with lag 0. The broker and independent
admin reader confirmed an empty group afterward. A separate process-list
check confirmed the API and dashboard remained active without either worker.

The post-ingestion snapshot showed **131 alerts** (129 legacy, one completed,
one pending), one prior claim, **two rejections** and zero 007 rows. The new
alert was the only queued job. Excluding the new alert and new-topic rejection,
all six original table fingerprints matched the protected baseline, including
the E6 rejection and embeddings. The event-to-save interval included
the deliberate pause before inference. No inference ran during publication.

## Normal enrichment result

**Batch 1 closed.** On 29 December 2026 the owner confirmed the new pending
alert with no claim, then authorized a single normal worker attempt against
the existing 473 chunks. Both pinned catalog entries were checked before and
after at the approved LAN origin. The owner accepted the unverified legacy
embedding weights and the absence of a hard transport request cap. There
was no re-embedding. Catalog checks cannot prove immutable model execution.

| Retained observation | Result |
| --- | --- |
| Normal worker | One slot, one allowed attempt, 007 enabled. One matching event and successful claim. SIGINT drain and exit 0. |
| Attempt 1 UTC | Claimed 07:04:51.935191, finished 07:05:18.485061. Finish matched enrichment save time. |
| Context / retrieval / generation | OK / OK / OK, two documents. Retrieval 5,768,353,122 ns, generation 20,756,275,660 ns. |
| Intervals | Claim to finish 26.549870 s. Source to save 233.956184 s includes the deliberate approval pause. |
| Retained totals | 131 alerts (129 legacy, two completed), two lifetime claims, one completed 007 record, two rejections. No queued or failed alerts, outstanding lease, error or retry. Original row comparisons matched excluding the controlled additions. |
| Owner evidence | Screenshot confirmed the same alert's completed attempt timeline, three OK stages, two documents, retrieval 5,768.353 ms and generation 20,756.276 ms. |

The later 31 December read-only reconciliation found the same completion,
no local API, Streamlit or workers, free ports 8000/8501 and an inactive
consumer group at committed 4, end 4 and lag 0. Graceful API and Streamlit
shutdown was not confirmed across the interrupted session. No additional
browser assertions are credited. The normal run measured neither transport
request count, hit distances, provider token usage nor response quality.
The three-POST [disposable execution](ollama-attempt.md#verified-result)
was separate.

## Preserve existing data

- From the repository root use the existing Python 3.11 environment, local
  Docker daemon and normal `docker-compose.yml`. Verify the existing project,
  container IDs, mounts, database volume and broker storage first. If these
  exact containers are stopped, an approved `docker compose -f docker-compose.yml start db kafka`
  starts them without creation. Never recreate a missing broker or volume.
  The host Compose ports are published beyond loopback. Require a trusted,
  firewalled machine. Do not use `down`, reset offsets or run `init_db.py`.
- Confirm the PostgreSQL host, database, role, schema search path and server
  identity independently with the application and migration roles. Require
  unqualified ORM names to resolve to the intended public tables. Check
  [001 and 002](alert-persistence-foundation.md#deployment-and-recovery)
  are present, including the integer alert key, workflow columns, unique event
  identity and rejection coordinates. Do not rerun them. Before Gate 2A the
  attempts table had to be absent. Now require the verified 007 schema. No 003–006
  dependency. Verify pgvector, the existing vector table and its embedding
  provenance, dimension 768, readable content and `langchain_id`. No reindexing,
  uploads or corpus replacement.
- Quiesce all writers, readers with long transactions, legacy consumers,
  worker supervisors and external producers. Check locks. Require **zero**
  PENDING, PROCESSING and RETRY_PENDING rows, including future retries and
  unexpired leases. The worker and its maintenance loop scan the whole table.
  A one-attempt budget could exhaust unrelated jobs. Never clear a queue to
  make this check pass.
- Take a fresh owner-only custom-format backup, verify checksum and archive
  contents, and require a successful isolated restore check with the needed
  extensions. Preserve role/grant recovery information. Record baseline counts,
  sequence positions and private deterministic comparisons of existing rows
  across patients, histories, alerts, rejections, embeddings and existing traces. Compare
  in place or against the secured restore. Report only counts and equality.
  [E6](alert-persistence-foundation.md#controlled-activation-e6) is historical,
  never a substitute for preflight.

Use these aggregate checks before migration, after migration and between
stages. The initial absence check applied only before 007. Now preserve
the existing attempt table and check its count separately. Do not infer
queue safety from a dashboard total that omits PROCESSING.

```sql
BEGIN READ ONLY;
SELECT to_regclass('public.alert_enrichment_attempts') IS NOT NULL AS has_attempts;
SELECT enrichment_status, count(*) AS alerts, sum(enrichment_attempts) AS claims
FROM public.clinical_alerts GROUP BY enrichment_status ORDER BY enrichment_status;
SELECT count(*) AS rejections FROM public.ingestion_rejections;
COMMIT;
```

### Migration checkpoint

[007](../migrations/007_alert_enrichment_attempts.sql) creates one table in
its own transaction with a five-second lock timeout, a foreign key to
`public.clinical_alerts` and primary key `(alert_id, attempt)`. No historical
rows are backfilled. Linked alerts cannot simply be deleted. There is no
automatic expiry. Check the reviewed file SHA-256 before any gated execution.

```text
5989b270fb45435112f12827df2e86566b62731aa2e853159775756e52d03146
```

The [target-bound migration command](operations-batch1.md#gate-2a-migration-007)
ran once with the verified container socket and protected backup. Do not
repeat it. The following describes the verification procedure.

Reconnect independently. Verify committed DDL, constraints, zero attempt
rows, unchanged originals and sequence positions. Verify worker SELECT,
INSERT and UPDATE on attempts plus its existing workflow rights, and API
SELECT on attempts. Check effective privileges, including any row policies.
The worker startup projection alone cannot prove write access. On a timeout,
lost acknowledgment or mismatch leave processes off and reconcile committed
state first. Do not blindly rerun, drop the table or restore over newer data.

## Normal launch sequence

Run each block in its own terminal from the repository root, using the same
verified branch and environment. In application terminals provide only the
approved process-local PostgreSQL settings from a trusted configuration
source, including `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`,
`POSTGRES_USER_NAME`, `POSTGRES_PASSWORD`, `POSTGRES_CLINICAL_ALERTS_TABLE=clinical_alerts`,
`POSTGRES_PATIENTS_TABLE=patients` and `POSTGRES_MEDICAL_HISTORY_TABLE=medical_history`.
Do not print secrets, source an unreviewed file or put passwords on the
command line. Start with clean shells free of model keys, proxies, tracing
credentials and external instrumentation. Use these common settings in each
terminal. The simulator and dashboard do not need database credentials.

```sh
# Start in the Sentinel Health Agent repository root.
export PYTHON_DOTENV_DISABLED=1 STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
export LANGSMITH_TRACING=false LANGSMITH_TRACING_V2=false LANGCHAIN_TRACING=false
export LANGCHAIN_TRACING_V2=false LANGFUSE_TRACING_ENABLED=false OTEL_SDK_DISABLED=true
export DO_NOT_TRACK=1 RAGAS_DO_NOT_TRACK=true
```

If the database variables are not already supplied, the following optional
shell function uses the verified local file without sourcing it or printing
its contents. Define it only in backend terminals after confirming the eight
PostgreSQL settings above are the only `POSTGRES_*` entries and match the
approved target. Use a fresh shell per service. These commands are references
for owner operation. Never start a second copy of a running process.

```sh
sentinel_backend() {
  ../.sentinel-phase12-venv/bin/python -B -c '
import os, sys
from dotenv import dotenv_values
cfg = dotenv_values(".env", interpolate=False)
os.environ.update({k: v for k, v in cfg.items() if k.startswith("POSTGRES_")})
os.execv(sys.executable, [sys.executable, "-B", "-m", *sys.argv[1:]])
' "$@"
}
```

With this function, substitute `sentinel_backend` for
`../.sentinel-phase12-venv/bin/python -m` in A, C and E only. Keep all
process-local overrides, including the empty API model host.

**A. Operations API.** Verify ports 8000 and 8501 are free. This runs the
clinical API with the protected reads. Keep optional API RAG off and do not
start a second Uvicorn instance.

```sh
OLLAMA_HOST='' ../.sentinel-phase12-venv/bin/python -m app.backend.operations --trace-attempts
```

Enter a new high-entropy 24–128 character printable ASCII phrase at the
hidden prompt. Require successful loopback binding and a healthy database
response from `curl -q --noproxy '*' -fsS --max-time 5 http://127.0.0.1:8000/health`.
Skip `/health/rag`, chat and upload. Only Operations reads have the phrase
boundary. Use a trusted single-user host.

**B. Dashboard.**

```sh
SENTINEL_OPERATIONS=1 SENTINEL_BACKEND_URL=http://127.0.0.1:8000 \
  ../.sentinel-phase12-venv/bin/python -m streamlit run app/dashboard/home.py \
  --server.address 127.0.0.1 --server.port 8501 --server.headless true
```

Open [Sentinel](http://127.0.0.1:8501) → **Operations**. Use **Read snapshot**
and **Read tracked alerts** with the phrase. Verify baseline counts, no
unavailable read and no reconstructed timings for older alerts. Legacy rows
remain aggregate-only. Verify denial clears prior rows with a different
well-formed phrase. These are prospective checks.

**C. Broker and ingestion.** Preserve [E6](alert-persistence-foundation.md#controlled-activation-e6)
as historical evidence. Its prior group position disappeared. The
[new topic and initial offset](operations-batch1.md#gate-2b-new-topic-and-initial-offset)
are already provisioned. Do not repeat setup. The following read-only commands
assume the verified local `health_kafka` container. Use the group description
again at assignment, catch-up and final stop.

```sh
export KAFKA_BOOTSTRAP_SERVERS=localhost:9092
export KAFKA_CONSUMER_TOPIC=sentinel-vitals-traced-20261229-0bd61c371dd7
docker exec health_kafka /opt/kafka/bin/kafka-cluster.sh cluster-id --bootstrap-server localhost:9092
docker exec health_kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 \
  --describe --topic "$KAFKA_CONSUMER_TOPIC"
docker exec health_kafka /opt/kafka/bin/kafka-get-offsets.sh --bootstrap-server localhost:9092 \
  --topic "$KAFKA_CONSUMER_TOPIC" --time earliest
docker exec health_kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 \
  --describe --group sentinel-alert-ingestion-v1
docker exec health_kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 \
  --describe --group sentinel-alert-ingestion-v1 --members --verbose
```

Confirm cluster `5L6g3nShT-eMCtK--X86sw`, topic ID `ISBdFMMRSJac_mK3xfwgtw`,
one healthy partition 0, inactive group, committed position in range and equal to the end
offset **B=0** on first activation, lag zero. Investigate any change before
proceeding. Offsets can expire. A recreated topic could reuse rejection
coordinates. If identity or positions cannot be verified, stop. A newly
approved unique empty topic needs explicit starting offsets and independent
readback per the [offset contract](alert-persistence-foundation.md#offsets-and-lifecycle).
Never use the legacy topic or reset an existing position.

```sh
../.sentinel-phase12-venv/bin/python -m app.backend.ingestion_worker
```

Require one group member assigned partition 0, still at B with zero lag.
Keep enrichment stopped. Reconfirm no intervening publication or new work.
Allow up to 60 seconds each for assignment and post-send catch-up. On expiry
stop the consumer gracefully and reconcile before any further action.

**D. Finite publication. Batch 1 completed. Do not replay its records.**
The following is the procedure for the recorded publication.
In the producer terminal repeat the two verified
Kafka exports above. Set `SYNTHETIC_ID` privately to exactly one confirmed
registered synthetic patient with approved synthetic history. Run once.

```sh
../.sentinel-phase12-venv/bin/python simulator.py \
  --bootstrap-servers "${KAFKA_BOOTSTRAP_SERVERS:?verified broker required}" \
  --topic "${KAFKA_CONSUMER_TOPIC:?verified topic required}" \
  --patient-id "${SYNTHETIC_ID:?approved synthetic ID required}" --demo
```

The [simulator](../simulator.py) sends four logical records with broker
acknowledgments and internal producer retries. Require offsets B through B+3
in order. On ambiguity, extra records, timeout or failure stop publication
and reconcile without a second invocation.

| Position | Expected durable result before enrichment |
| --- | --- |
| B | Normal reading, no new alert |
| B+1 and B+2 | Critical event and exact replay, one new PENDING alert, zero attempts, no advice |
| B+3 | One new INVALID_EVENT rejection at the matching source coordinates |

Require committed = end = **B+4** (4 for Batch 1), zero lag. Stop ingestion
with Ctrl+C, await successful drain and recheck the inactive group and saved
position. Reconcile independently using authorized metadata-only reads.
Check the new event UUID against the two abnormal records privately if
record-level attribution is required, using a bounded partition reader
without group membership or commits. Alert rows do not store Kafka offsets.
Avoid displaying raw records. Confirm unchanged old rows, no attempt records
for the new alert yet and exactly this one queued alert. Note its explorer reference and event
time while the API stays running.

**E. Traced enrichment. Completed for Batch 1. Do not repeat.**
Use the [owner LAN preflight](ollama-attempt.md#owner-preflight)
for the current origin and both full model digests. Confirm the approved corpus
and 768-dimensional vector schema. Set `APPROVED_ORIGIN` and `VECTOR_TABLE_NAME` explicitly.
Do not reuse a remembered IP. Allow network access only to the approved
database and model endpoint. Confirm clocks are synchronized for wall-time
comparisons.

```sh
OLLAMA_HOST="${APPROVED_ORIGIN:?approved LAN origin required}" \
  VECTOR_TABLE_NAME="${VECTOR_TABLE_NAME:?verified vector table required}" \
  MEDICAL_EMBEDDING_MODEL=nomic-embed-text:latest LLM_MODEL=llama3.2:latest \
  ../.sentinel-phase12-venv/bin/python -m app.backend.enrichment_worker \
  --trace-attempts --concurrency 1 --max-attempts 1
```

Legacy source association is established by the PDF file hash on all 473
chunks and the current configuration selects nomic-embed-text. No historical
model name or weight digest is recorded for those embeddings. Current catalog
checks cannot establish which weights generated them. Obtain the owner's
acceptance of that uncertainty before inference. Do not re-embed the corpus.

The normal worker polls continuously, with a 90-second enrichment budget,
180-second lease and retrying transient initialization. The attempt limit
applies per alert. Expect one query embedding over
existing vectors and one generation on success. The direct Ollama clients
lack the fixture's transport guard and digest enforcement. If a hard POST
ceiling is required, defer activation pending a separately reviewed worker
change. Do not substitute the fixture for this check.

Monitor the process and refresh the same reference. Stop on initialization
failure, unexpected work, uncertain finalization or a two-minute observation
deadline. Do not replay, reset a budget or mark an interrupted row complete.
On success require exactly one new COMPLETED alert and one completed trace
for attempt 1, matching saved/finish times, OK stages, actual document count
(up to two), measured retrieval and generation, no error or retry and no
remaining queued jobs. The intermediate PROCESSING state may be missed.
The fixture-specific banner is absent. Compare original rows and embeddings
again. Sequence advances from new inserts and conflict handling are expected.
Record source-to-save separately. It includes the deliberate pause before
starting enrichment, so it cannot establish steady-state pipeline latency.

**Shutdown and rollback.** Signal the worker with Ctrl+C once the outcome is
observed. Await drain and resource closure. Verify no further claims or group
movement. Close the browser, stop Streamlit, then stop Uvicorn with Ctrl+C.
Verify listener closure and discard the phrase. Leave existing infrastructure
and persisted evidence intact. For future temporary UI sessions prefer an
operator stop with bounded graceful drain and a timeout only as a fallback.
If tracing must be disabled, first reconcile outstanding leases and partial
traces. With approval restart all workers consistently without the trace flag
and omit it from the Operations host. Keep 007 and historical rows. A failed
trace write can roll back the associated workflow transition.

## Batch 2 controlled activation

**Verification record, 31 December 2026.** The owner reported PostgreSQL
17.8, **1 passed in 2.22s**, cleanup verified on the corrected disposable
008 run. The [initial assertion failure](PROJECT_STATE.md#current-milestone)
remains recorded. The optional scripted visual check was skipped.

The first retained read confirmed the owner and application target, 007
and 008 file checksums, seven tables, four sequences, 16 valid indexes and
43 validated constraints. Batch 1 totals and the stored attempt matched.
All six pre-007 table fingerprints matched after excluding the controlled
additions. All 473 vector rows passed the source hash, dimension and norm
checks. Historical embedding weights remain unknown. The Kafka cluster
and both topic IDs matched. Both ends were 4. The controlled partition
started at 0 with inactive group, committed 4 and zero lag at observation.

The initial quiescence check passed. The immediate pre-backup guard then
stopped on the combined client, lock, prepared transaction and scheduler
check **before creating the backup directory**. That result alone does
not identify the cause. No restore or retained DDL was attempted.

The separately approved read-only diagnosis found **three DBeaver client
sessions**. All three were idle, waiting for client input, outside a
transaction. There were no prepared transactions, conflicting locks or
detected database schedulers. The zero-other-clients guard still failed.
This establishes the blocker at diagnosis time. The earlier combined
check did not retain per-condition evidence. No sessions were terminated.
Disconnect the retained DBeaver data source and keep it disconnected
through verification. Require a fresh clear observation window and recheck
all guards immediately before backup.

**Protected backup and restore verified, 31 December 2026.** The owner
disconnected DBeaver. All 45 observations across 22.1 seconds were clear,
with unchanged insert, update and delete counters on all seven tables.
The original guard passed again immediately before the dump. The private
pre-007 fingerprints matched after excluding Batch 1 additions.

- Locate the pre-008 recovery directory under `~/.local/share/sentinel-backups/`
  using its UTC timestamp and verify the manifest digest below before use. The directory is 0700 and each file is 0600.
  Keep these local and private. No additional encryption was applied.
- `database.dump` is a 2,061,375-byte custom archive. SHA-256
  `cada0a00512997c8b76c1be53183ff18d3c8c7092154b568b887226fd205b925`.
  The inventory and complete archive read passed. `SHA256SUMS` also covers
  the password-free `roles.sql` and `baseline.private`. Its SHA-256 is
  `99c16c4b2c9cb4187ee0516c1e282b26c6d9df9bd56ecce85252dd719e8bcec1`.
- Isolated PostgreSQL 17.8 used the retained pgvector image, a fresh
  database system ID, synthetic password, no network, no published ports
  and tmpfs data. All seven full-row fingerprints including 007, all four
  sequence values and called flags, owners, role attributes, ACLs, three
  extensions, 60 columns, 16 indexes and 43 validated constraints matched.
  Only three equivalent constant-array casts required normalization.
  The retained source matched before and after backup and restore.
  The owned restore server shut down gracefully. Its container
  `7b299ade677a` and tmpfs were removed and absence verified.

**Gate 1 complete, 31 December 2026.** Following explicit approval, the
backup hashes and permissions, 008 checksum, original rows, schema, queue
and quiescence guards passed. The same-session guarded owner command
exited 0. Independent read-only connections verified both empty public
tables, 9 and 5 columns respectively, 7 and 3 validated checks, both
composite primary and foreign keys, unique valid indexes, expected ownership,
SELECT and INSERT rights and unchanged 007 permissions. Neither table had
non-owner grants, row security or user triggers. The complete pre-008
manifest matched for the seven prior tables and four sequences, including
the Batch 1 trace and all embeddings. The queue remained empty.
**Do not repeat the migration.** The command below is an execution record.

**Gate 2 verified.** The loopback API had detail reads enabled and API
RAG disabled. Database health and Streamlit readiness passed. Both anonymous
Operations reads returned 403 with no stored response. The owner confirmed
the baseline, Batch 1 timeline without 008 details and denied refresh clearing
the prior view. The session was paused before publication. Neither listener
was present at resumption.

**Gate 3 verified, 31 December 2026. Do not republish.** Under renewed
approval, the cluster and topic ID matched, partition 0 had earliest 0
and committed=end=4 with no members. One ingestion worker took exclusive
assignment. The simulator acknowledged offsets 4–7 once. Independent
bounded reads confirmed a normal record, identical critical records at
5 and 6 with one matching PENDING alert, and an INVALID_EVENT rejection
at 7 matching its payload digest. After catch-up, SIGINT drained ingestion
with exit 0. The inactive group held committed=end=8 and zero lag.

The resulting 132 alerts included 129 legacy, two completed and one pending
with zero claims. There were three rejections, one historical 007 attempt
and empty 008 tables. Prior row fingerprints matched, including embeddings.
The first sequence comparison raised a Python TypeError because
`pg_sequences.last_value` was NULL for an uncalled sequence. Direct
`last_value` and `is_called` reads against the private manifest confirmed
unchanged called flags, alert sequence +2, rejection sequence +1 and both
others unchanged. No second publication occurred.

**Gate 4 execution verified, 31 December 2026.** The owner restarted the
loopback UI and protected API and approved one normal traced worker claim.
The worker used the existing 473 vectors, concurrency 1 and max attempts 1.
Both full catalog pins matched before and after. The sole pending alert
progressed to PROCESSING then COMPLETED. SIGINT drained the worker with
exit 0. Independent readback matched the same event and finish/save time.
Context, retrieval and generation were OK with no error, lease or retry.

| Persisted measurement | Result |
| --- | --- |
| Attempt 1 claim and finish UTC | 05:34:25.649863 to 05:34:54.304261 |
| Worker retrieval and generation | 7,763.400 ms and 20,864.920 ms |
| Rank 1 and 2 cosine distances | 0.30727634982607543 and 0.3252450227737379, both opaque references present |
| Reported generation model | `llama3.2:latest` |
| Prompt and output tokens | 496 and 39 |
| Provider load, prompt, output and total | 18,802.992 ms, 1,483.113 ms, 437.163 ms and 20,786.797 ms |
| Claim to save | 28.654398 s |
| Source event to save | 1,384.471781 s including the manual pause before inference |

**Owner browser confirmation.** In the protected Alert explorer, the
previously pending alert showed Attempt 1 COMPLETED and all three stages
OK. The owner confirmed two documents, both ranks and displayed cosine
distances (approximately 0.30727635 and 0.32524502), both worker timings,
the model tag, both token counts and all four provider timings against the
readback above. The wall-clock intervals came from database timestamps.
The owner-run API and dashboard were still listening at the visual checkpoint.
On 31 December 2026 the final process and listener check found no matching
application processes and no TCP listeners on 8000 or 8501. This confirms
shutdown. The exit method and status of the two owner terminals were unobserved.

There were 132 alerts (129 legacy, three completed), three rejections,
three lifetime claims, two 007 attempts, one 008 details row and two hits.
No jobs remained queued. Original records including the earlier attempt,
embeddings and sequence positions matched the pre-inference state. The
inactive group remained at committed=end=8, zero lag. Historical embedding
weights are unverified. Catalog checks do not prove immutable execution
weights. No transport request count, retrieval relevance or clinical quality
was established. Do not repeat this execution.

**Procedure.** No DDL, publication, worker startup or inference is
authorized by this procedure. Reuse the existing processes and commands.
Do not recreate Batch 1. Stop at any mismatch, missing offset, uncertain
write or timeout. Never reconstruct previous hits.

1. **Disposable first.** Follow the [PostgreSQL gate](operations.md#postgresql-gate)
   after approval. Require the extended test, rollback evidence and owned
   cleanup. The [scripted visual gate](operations.md#visual-gate) is optional
   and separate. Neither establishes actual Ollama metadata availability.
2. **Fresh retained preflight and recovery point.** Obtain separate approval.
   Repeat the [preservation checks](#preserve-existing-data) on the exact
   retained host, database, system ID, owner and schema. Compare against
   the [final Batch 1 state](#normal-enrichment-result). Verify 007, all
   seven existing tables, four sequences and an empty queue with writers
   stopped. Require a new private backup, checksum, isolated restore and
   row/sequence equality including 007. The pre-007 backup is insufficient.
   Confirm no conflicting names, schema changes, readers, scheduled writers
   or prepared transactions. Review [008](../migrations/008_alert_attempt_details.sql)
   with SHA-256 `dc4adfdf3332cab352049d40e870c85f2da2b7dbde003d07b739fee5a8d7800f`.
3. **008 execution record, already completed.** From the repository
   root, for the unchanged verified Batch 1 container only, use the owner
   socket. The file owns BEGIN/COMMIT with a five-second lock timeout.
   The same-session guard checks identity and aggregates immediately before
   the file. It cannot exclude a new writer, so hold the writer pause throughout.
   Never rerun 001, 002 or 007.

```sh
(
  set -eu
  ddl=migrations/008_alert_attempt_details.sql
  test "$(sha256sum "$ddl" | cut -d' ' -f1)" = dc4adfdf3332cab352049d40e870c85f2da2b7dbde003d07b739fee5a8d7800f
  cid=954dca63b2d4ccc0e77339711f6c4bc3f2b0863f11636cf03342020ccdebc9f1
  guard=$(cat <<'SQL'
DO $check$
BEGIN
  IF NOT EXISTS (
    SELECT FROM pg_control_system()
    WHERE system_identifier = 7608711158675828774 AND NOT pg_is_in_recovery()
      AND current_schema() = 'public'
      AND current_user::regrole::oid =
          (SELECT datdba FROM pg_database WHERE datname = current_database())
      AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE datname = current_database()
          AND pid <> pg_backend_pid() AND backend_type = 'client backend')
      AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database = current_database())
      AND (SELECT count(*) = 131 AND count(*) FILTER (WHERE enrichment_status = 'LEGACY') = 129
          AND count(*) FILTER (WHERE enrichment_status = 'COMPLETED') = 2
          AND sum(enrichment_attempts) = 2 FROM public.clinical_alerts)
      AND (SELECT count(*) FROM public.ingestion_rejections) = 2
      AND (SELECT count(*) = 1 AND bool_and(attempt = 1 AND outcome = 'COMPLETED'
          AND retrieval_ns = 5768353122 AND generation_ns = 20756275660)
          FROM public.alert_enrichment_attempts)
      AND to_regclass('public.alert_attempt_details') IS NULL
      AND to_regclass('public.alert_retrieval_hits') IS NULL
  ) THEN
    RAISE EXCEPTION 'Target or baseline mismatch. Stop.';
  END IF;
END;
$check$;
SQL
  )
  docker --host unix:///var/run/docker.sock exec -i \
    -e PGOPTIONS='-c statement_timeout=20000 -c lock_timeout=5000' \
    "$cid" sh -ec 'exec psql -X -w -qAt -v ON_ERROR_STOP=1 -h /var/run/postgresql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1" -f -' sh "$guard" \
    < "$ddl"
)
```

Reconnect independently. Verify both new tables are empty and owned as
expected, both composite primary keys, both foreign keys, all constraints
and effective permissions (worker SELECT and INSERT, API SELECT, existing
007 rights unchanged). Require identical original rows, sequences and
queue state. Stop and reconcile any uncertain result before another action.

4. **Protected read gate.** After approval use the clean terminal settings
   and optional database helper under [normal launch](#normal-launch-sequence).
   Replace A with the command below, follow B unchanged and use the hidden
   phrase locally. Existing 007 history must still show Batch 1 timings
   with **no stored rankings or provider statistics**. Confirm a denied
   refresh clears the snapshot.

```sh
OLLAMA_HOST='' ../.sentinel-phase12-venv/bin/python -m app.backend.operations --trace-details
```

5. **Gate 3 execution record. Already completed, do not repeat.** Recheck C, including
   the exact partition and group. Use **B=4** only if committed and end
   both still equal 4 with zero lag and no members. Never infer or reset an
   expired position. Verify a single assigned consumer, approved synthetic
   subject, no competing writers and both current model pins before requesting
   publication approval. Apply D once to a **new** four-record batch with
   fresh event IDs. Require offsets 4–7, one new pending alert, one rejection,
   duplicate suppression, inactive group after drain and committed=end=8.
   Existing rows must match. Only that new alert may be queued.
6. **Gate 4 execution record. Already completed, do not repeat.** Reconfirm the current owner-approved origin and
   [pins](ollama-attempt.md#owner-preflight), vector target, queue isolation,
   acceptance of the historical embedding uncertainty and lack of a hard
   model-request ceiling in E. After explicit approval use this replacement
   for E, with the same stop rules and two-minute observation deadline.

```sh
OLLAMA_HOST="${APPROVED_ORIGIN:?approved LAN origin required}" \
  VECTOR_TABLE_NAME="${VECTOR_TABLE_NAME:?verified vector table required}" \
  MEDICAL_EMBEDDING_MODEL=nomic-embed-text:latest LLM_MODEL=llama3.2:latest \
  ../.sentinel-phase12-venv/bin/python -m app.backend.enrichment_worker \
  --trace-details --concurrency 1 --max-attempts 1
```

Stop intake once finalized and verify graceful drain. In **Operations →
Alert explorer** read page 1 again. Compare the new attempt with independent
metadata-only reads joining both 008 tables on **both** keys. Require one
new completed 007 attempt, one details row and consecutive ranks matching
the returned count (at most two). Check actual distances and optional
provider fields, including missing values, against the protected response.
Confirm old rows unchanged, no additional queued work, 132 alerts, three
rejections, two 007 attempts and no further group movement. Record actual
observations only. Stop the UI and API as above. To disable details, leave
both tables intact and use only `--trace-attempts` at the next approved
launch. No runtime fallback, backfill, truncation or repair by replay.
