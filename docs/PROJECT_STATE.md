# Sentinel Health Agent project state

Sentinel monitors synthetic patient vitals from Kafka, stores clinical alerts in PostgreSQL and presents them in Streamlit. The backend uses retrieval-augmented generation (RAG) and local models for advice. The reliability goal is to preserve an alert even when retrieval or inference is unavailable.

## Current milestone

**Phase 9.1D — durable AI enrichment implemented and locally verified on the feature branch. Independent review and merge are pending.**

**AI-assisted development workflow — W1 through W4 complete.**

- **W1** established shared repository context and engineering instructions.
- **W2** established Git and agent coordination.
- **W3** added automated quality gates. Hosted [CI](../.github/workflows/ci.yml) run #1 succeeded at `fe4ed81`. That historical result does not establish CI status for Phase 9.1D.
- **W4** added three [repository skills](../README.md#repository-codex-skills). All three passed explicit file-based procedural validation in PyCharm. Native discovery remained unavailable after restart. The cause is unknown.

W3.2 verified a clean Python 3.11 installation, `pip check` and 221 passing unit tests locally. After formatting in W3.3, all 54 Python files passed Ruff lint and format checks and all 221 unit tests passed again. See [local verification](../README.md#ci-and-local-verification). Workflow changes do not authorize deployment, database changes or consumer activation.

## Completed work

- **Phases 7 and 8** are complete. The [README](../README.md) describes the application, setup and component layout.
- **9.1A** established stable event identities, alert enrichment state and readers that can display alerts while advice is unavailable.
- **9.1B** added standalone validation and idempotent alert persistence without requiring retrieval or inference.
- **9.1C** added durable rejection handling and a Kafka coordinator with manual acknowledgments, ordered partition processing and recovery tests. PR #17 merged this work.
- **9.1D** adds the PostgreSQL enrichment store (D1, `48f1ed8`), independent advice generation (D2, `d5cb07b`) and bounded standalone worker (D3, `dcaa74b`). D4 verifies their interaction on fresh and migrated disposable databases. See the [worker contract](alert-persistence-foundation.md#phase-91d-durable-enrichment).

## What runs today

**Active application path.** FastAPI still starts the enrichment-first consumer. It initializes retrieval before consumption and generates advice before saving an alert. A retrieval or inference failure can therefore still leave an alert unrecorded. “Active” describes the configured application path, independent of whether any local services are running.

**Implemented but inactive.** The durable Kafka coordinator and standalone enrichment worker remain disconnected from FastAPI startup. The coordinator can commit a pending alert before acknowledgment. The worker independently claims and updates that alert. Ingestion replay preserves enrichment and a stale owner cannot overwrite a successor. External inference can repeat. These guarantees do not apply to the active consumer. See the [delivery contract](alert-persistence-foundation.md#phase-91c-durable-kafka-delivery) for acknowledgment rules and limits.

## Immediate roadmap

1. **9.1D — review.** Review D1–D4 together for a single PR. Keep both new runtime components inactive. Hosted CI for this branch remains unverified.
2. **9.1E — controlled cutover.** After worker readiness, obtain explicit approval before switching consumers. The plan uses a fresh synthetic dataset and a fresh Kafka topic while preserving the database schema, migration history, RAG knowledge base and existing backups. Verify the target schema and explicitly initialize and confirm the consumer group's starting offsets before activation.

## Deployment and verification baseline

On the existing application database, **migration 001 is applied** and must not be rerun. **Migration 002 is unapplied.** Fresh ORM schema creation and disposable integration runs do not establish deployment status. Consult the [migration and recovery notes](alert-persistence-foundation.md#deployment-and-recovery) before planning any database work.

D4 on `dcaa74b` plus local test and documentation changes recorded **463 passed, 0 failed, 0 skipped** across 332 offline unit, 112 disposable PostgreSQL and 19 disposable Kafka tests. The 20 combined enrichment cases are included in the PostgreSQL total. See [verification evidence and limits](alert-persistence-foundation.md#phase-91d-verification). No live Ollama, application infrastructure or deployment was exercised.

For engineering rules, approvals and session startup, follow [AGENTS.md](../AGENTS.md).
