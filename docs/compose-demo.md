# Isolated synthetic Compose demo

The initial four-record smoke run, owner visual inspection and guarded cleanup
passed locally. The [restart exercise](#controlled-restart-results) used a
separate fresh project. Each new execution requires explicit approval. No
hosted result is claimed for this checkpoint.

## Static verification

Run `python deploy/check_compose.py` from the repository root with Python 3.11
and a system Docker CLI with Compose v2 or the owner-approved 5.1.4 plugin. The script renders the default and
`ai` profiles using synthetic values, an empty temporary Docker configuration,
a nonexistent daemon socket and `--env-file /dev/null`. It checks service sets,
project resources, ports, connection targets and readiness dependencies.
It does not build, pull, launch services or validate image contents.

The [offline environment](../README.md#ci-and-local-verification) also applies to
focused tests. Use `tests/unit/test_dashboard.py` for Streamlit AppTest with mocked
HTTP, `tests/unit/test_api_lifecycle.py` for ASGI and database doubles and
`tests/unit/test_demo_preparation.py` for Kafka and target guards.

## Isolation and process order

Use [compose.demo.yaml](../compose.demo.yaml) alone. The [host workflow](../README.md#6-controlled-startup-and-shutdown)
has separate containers, credentials, stored positions and application data.
Never combine the files or use host database, broker, patient or model settings.

- Each fresh run has a unique project, bridge network, PostgreSQL volume,
  Kafka volume and KRaft cluster ID. Neither infrastructure port is published.
  The existing group name `sentinel-alert-ingestion-v1` belongs to this private
  broker. The host broker has independent offsets.
- [The image](../deploy/Dockerfile) runs the Python processes as a non-root user.
  The [build allowlist](../deploy/Dockerfile.dockerignore) limits inputs to
  application Python sources, the [fixed synthetic case report](../app/dashboard/phase14.json),
  the simulator, demo helper and runtime requirements.
  There are no host data mounts. Direct versions are pinned. Base image tags
  and transitive packages can change between builds.
- After PostgreSQL TCP readiness and Kafka topic listing succeed,
  [bootstrap](../deploy/demo.py) checks the configured target, cluster identity,
  advertised listener and fresh broker. It requires no public tables, enables
  pgvector and creates four application ORM tables plus one synthetic patient
  in a transaction. No migration or standalone schema is applied.
- Bootstrap creates one partition of `sentinel-demo-vitals`, waits for its leader,
  requires beginning and end offsets of zero and no saved position, then commits
  and verifies zero. Bootstrap is single-use. PostgreSQL and Kafka changes
  are separate operations. Stop on partial failure and review owned cleanup.
  Never reset offsets or rerun bootstrap against retained state.
- The API and ingestion wait for bootstrap success. API `/health` checks the
  database. Ingestion health checks one stable group member assigned partition
  zero. Assignment alone cannot prove persistence or progress. Streamlit
  waits for API health and checks its own `/_stcore/health` endpoint.
- Only the API on `127.0.0.1:18000` and dashboard on `127.0.0.1:18501`
  are published. These routes have no application authentication. Use a
  trusted local machine and synthetic values only. The API has no AI settings,
  so chat and indexing are unavailable. A pending alert is expected.
- Optional enrichment is a separate `ai` profile. A future approved fresh run
  would require an explicitly reachable `DEMO_OLLAMA_HOST`,
  `DEMO_EMBEDDING_MODEL` and `DEMO_LLM_MODEL`. It changes the pending-alert
  expectation and does not enable API chat. Keep it off for the first run.

## Phase 15.2 execution prerequisites

Obtain independent isolation review and explicit authorization for the exact
revision, local daemon, image acquisition/build, synthetic writes, one finite
publication, shutdown and disposal of owned resources. No model calls,
application access, load test or offset repair are part of this smoke check.

1. Require a local Linux Docker Engine, Compose v2 or the owner-approved 5.1.4 plugin with BuildKit and a clean
   shell with no Compose overrides, injected proxy settings, tracing or model
   credentials. Verify ports 18000 and 18501 are free. Confirm build access to
   `python:3.11-slim` and the pinned Python requirements, plus local availability
   or approved pulls of `pgvector/pgvector:pg17` and `apache/kafka:3.7.1`.
   Record image IDs for the run.
2. Start in the repository root. In a dedicated shell with command tracing off,
   use fresh process-only values. Do not write an env file, display credentials,
   capture expanded Compose configuration or dump container environments.

```sh
export DEMO_RUN="$(python -c 'import secrets; print(secrets.token_hex(8))')"
export DEMO_DB_PASSWORD="$(python -c 'import secrets; print(secrets.token_hex(24))')"
export DEMO_CLUSTER_ID="$(python -c 'import secrets; print(secrets.token_urlsafe(16))')"
demo_compose() {
  docker compose --env-file /dev/null -p "sentinel-demo-$DEMO_RUN" -f compose.demo.yaml "$@"
}
```

3. Confirm the project has no existing containers, networks or volumes by
   name and Compose project label. Check that the reviewed build context
   contains only intended source. Run static validation again. Use
   `demo_compose up -d --build` once. Allow up to three minutes after build
   for readiness. Check `demo_compose ps -a` for bootstrap exit zero, all
   five long-running services healthy, expected mounts and loopback mappings.
   Stop on unexpected ownership, failed health, extra services or timeout.
4. Confirm the API and dashboard show only the seeded synthetic patient and
   empty alerts. Issue the following command **once** after assignment.
   A timeout is an uncertain outcome. Do not retry automatically.

```sh
demo_compose exec -T ingestion python simulator.py --demo \
  --bootstrap-servers demo-kafka:29092 --topic sentinel-demo-vitals \
  --patient-id PAT-DEMO0001
```

5. Within 60 seconds require four acknowledgments, one pending alert visible
   through history and both alert pages, one durable rejection and no duplicate
   alert. Check counts only in the owned database. Check group offset and
   end offset 4 with zero lag on the owned broker. Record aggregate evidence
   only. Confirm the dashboard distinguishes empty history from service errors.
6. Close the dashboard, stop ingestion with `demo_compose stop ingestion` and
   verify clean exit, inactive group and preserved position before stopping
   the API and infrastructure. The Python services use init signal forwarding
   and a 60-second grace period, extended to 120 seconds for optional enrichment.
   On any failure stop the scenario, retain sanitized diagnostics and verify
   ownership before cleanup. Only for the authorized disposable project, use
   `demo_compose down --volumes` and verify no owned containers, network or
   volumes remain. Record retained build images separately. Never prune globally.
   Close the dedicated shell.

## Bounded restart workload

This is a separate, explicitly approved run on a **fresh** default project.
Do not send the four-record smoke demo or run the continuous producer.
The [workload helper](../deploy/restart_workload.py) uses the existing API
image as an execution environment so it remains available while ingestion is
stopped. It has no application route. No new dependencies or mounts are needed.

### Offline rehearsal

Use the [offline environment](../README.md#ci-and-local-verification) with
`tests/unit/test_restart_workload.py`, `test_demo_preparation.py`,
`test_alert_ingestion.py` and `test_simulator_event_identity.py` under
`tests/unit`. Run `python deploy/check_compose.py`. Review the utility,
source and image identities, project ownership, restart and disposal plan
before requesting approval for runtime execution and cleanup.

### Controlled sequence

1. Use the fresh project and credential setup above. Reuse the verified
   images by supplying a second Compose file containing **only** the four
   `services.<name>.image` entries for bootstrap, api, ingestion and dashboard.
   Check local image IDs and the two infrastructure tags before startup.
   Use `up -d --no-build --pull never` once with both files. Keep the default
   profile. Verify exactly six owned containers, five healthy services,
   bootstrap exit zero, isolated mounts, network membership and loopback ports.
   Retain IDs and start times for ownership checks before each transition.
2. Set process-only `KAFKA_BOOTSTRAP_SERVERS=demo-kafka:29092` and
   `KAFKA_CONSUMER_TOPIC=sentinel-demo-vitals` in the clean shell. Preserve
   the same fresh `DEMO_CLUSTER_ID`. With `api_id` set to the verified API
   container ID, use the following invocation for each named stage, once only.

```sh
docker exec -i -e DEMO_CLUSTER_ID -e KAFKA_BOOTSTRAP_SERVERS -e KAFKA_CONSUMER_TOPIC \
  "$api_id" python -Bu - "$stage" < deploy/restart_workload.py
```

3. Run `first`. Require 0/0 on entry and 50/50 committed/end on exit.
   Verify 20 pending alerts and five rejections. Stop only the owned ingestion
   container with `docker stop --time 60 "$ingestion_id"` and require exit zero.
4. Run `second`. It requires an empty group at 50/50 and reconciles the
   persisted first batch **before** sending. Require the group to stay empty,
   unchanged database results and 50/100 afterward.
5. Run `recover` as an observer. Only after its readiness message, issue
   `docker start "$ingestion_id"` in a second local shell or from a supervising
   process. Preserve the original container. Never rerun Compose up, bootstrap
   or any offset initialization. Require 100/100, exact reconciliation and
   unchanged IDs with only ingestion's start time changed.
6. Stop ingestion gracefully again and require exit zero. Run `stopped` to
   confirm an empty group at 100/100 and unchanged final records. Recheck
   ownership, use the same project and files for `down --volumes`, and verify
   absence by name and label. Retain images. On unexpected state, ambiguous
   publication or timeout, halt the scenario and review before further action.
   Each utility stage has a 60-second safety ceiling. Never replay a stage
   automatically. The observer manually assigns one partition and never commits.

Offsets 0–19 and 50–69 are normal. Offsets 20–39 and 70–89 are new critical
events. Offsets 40–44 repeat 20–24, and 90–94 repeat 25–29 byte for byte.
The last five of each batch are invalid. The producer checks every acknowledgment
in order with retries disabled. Reconciliation compares full sets and counts
of alert identities, patient, heart rate, status, event time, pending state,
attempt count and advice. Rejections must match topic, partition, offset, code,
null event ID and the SHA-256 of the exact sent value.

### Measurement boundaries

Use monotonic clocks. Publication covers first send through the 50th broker
acknowledgment per batch. Batch one processing includes concurrent publication
through first observed commit 50. Recovery is measured on the host from issuing
the ingestion start command through receipt of the observer's commit 100 line.
The observer's own recovery timer starts before the host start command, so
use the host interval for recovery throughput. Divide 50 input records by each
corresponding interval. Observations include polling (50 ms sleep between reads)
and client overhead. Reconciliation follows the commit observation. The
stopped backlog is end minus committed. These measures do not establish
per-record latency, maximum capacity, abrupt-crash behavior or in-flight replay.

### Controlled restart results

One approved local run used the six retained runtime images, the default
profile and a fresh isolated project. No pull, build, model or application
database was involved. The focused offline rehearsal passed 110 tests.

| Checkpoint | Committed | End | Lag | Pending | Rejected |
|---|---:|---:|---:|---:|---:|
| Initial assignment | 0 | 0 | 0 | 0 | 0 |
| First 50 acknowledged and drained | 50 | 50 | 0 | 20 | 5 |
| Graceful stop, group empty | 50 | 50 | 0 | 20 | 5 |
| Second 50 acknowledged, group empty | 50 | 100 | 50 | 20 | 5 |
| Same ingestion container restarted | 100 | 100 | 0 | 40 | 10 |
| Final graceful stop, group empty | 100 | 100 | 0 | 40 | 10 |

| Observed interval | Seconds | Input records/s |
|---|---:|---:|
| First publication | 0.175643 | 284.67 |
| Second publication | 0.121537 | 411.40 |
| First send to observed commit 50 | 5.265953 | 9.49 |
| Ingestion start request to observed commit 100 | 6.121610 | 8.17 |

Both batches received all 50 ordered acknowledgments. Exact reconciliation
found no missing, extra or duplicate alert rows and all 10 expected invalid
records. Five second-batch duplicates referenced already persisted first-batch
events. They were queued during the stop and handled after restart. Only the
ingestion start time changed. Both stops exited zero. The final ownership
check and disposal removed six containers, one network and two volumes.
All six runtime images remained available. These are single-run observations
under the measurement boundaries above.
