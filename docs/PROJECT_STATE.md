# Sentinel Health Agent project state

Sentinel monitors synthetic patient vitals from Kafka, stores clinical alerts in PostgreSQL and presents them in Streamlit. The backend uses retrieval-augmented generation (RAG) and local models for advice. The reliability goal is to preserve an alert even when retrieval or inference is unavailable.

## Current milestone

**W1.2 — shared development context.** The current work is development workflow optimization. This page gives human developers and AI assistants a common starting point. The next application implementation phase is 9.1D. Workflow changes do not authorize application deployment, database changes or consumer activation.

## Completed work

- **Phases 7 and 8** are complete. The [README](../README.md) describes the application, setup and component layout.
- **9.1A** established stable event identities, alert enrichment state and readers that can display alerts while advice is unavailable.
- **9.1B** added standalone validation and idempotent alert persistence without requiring retrieval or inference.
- **9.1C** added durable rejection handling and a Kafka coordinator with manual acknowledgments, ordered partition processing and recovery tests. PR #17 merged this work.

## What runs today

**Active application path.** FastAPI still starts the enrichment-first consumer. It initializes retrieval before consumption and generates advice before saving an alert. A retrieval or inference failure can therefore still leave an alert unrecorded. “Active” describes the configured application path, independent of whether any local services are running.

**Implemented but inactive.** The durable Kafka coordinator and standalone ingestion path are tested but disconnected from FastAPI startup. They can persist a pending alert before enrichment and handle replay idempotently. Their delivery guarantees do not apply to the active consumer. See the [delivery contract](alert-persistence-foundation.md#phase-91c-durable-kafka-delivery) for acknowledgment rules and limits.

## Immediate roadmap

1. **9.1D — durable AI enrichment workers.** Implement independent processing of pending alerts, including lease ownership, recovery of expired work, bounded retries and terminal failures. Keep ingestion independent of RAG and Ollama availability. Leave the coordinator inactive during worker development.
2. **9.1E — controlled cutover.** After worker readiness, obtain explicit approval before switching consumers. The plan uses a fresh synthetic dataset and a fresh Kafka topic while preserving the database schema, migration history, RAG knowledge base and existing backups. Verify the target schema and explicitly initialize and confirm the consumer group's starting offsets before activation.

## Deployment and verification baseline

On the existing application database, **migration 001 is applied** and must not be rerun. **Migration 002 is unapplied.** Fresh ORM schema creation and disposable integration runs do not establish deployment status. Consult the [migration and recovery notes](alert-persistence-foundation.md#deployment-and-recovery) before planning any database work.

Before PR #17 merged, separate regression commands recorded **302 passed, 0 failed, 0 skipped**. The [verification section](alert-persistence-foundation.md#phase-91c-verification) contains the breakdown, opt-in commands and boundaries of real infrastructure coverage. This is historical evidence for that milestone.

For engineering rules, approvals and session startup, follow [AGENTS.md](../AGENTS.md).
