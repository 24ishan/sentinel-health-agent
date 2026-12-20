# Sentinel Health Agent project state

Sentinel monitors synthetic patient vitals from Kafka, stores clinical alerts in PostgreSQL and presents them in Streamlit. The backend uses retrieval-augmented generation (RAG) and local models for advice. The reliability goal is to preserve an alert even when retrieval or inference is unavailable.

## Current milestone

**Phase 11 — Independent ChatGPT review approved the consolidated changes for PR preparation following [controlled standalone verification](agent-orchestration.md#controlled-phase-11-results).** Phase 11.3 passed independent ChatGPT source review within the standalone synthetic scope. The live cancellation and combined tests were added subsequently. The consolidated commit, PR, hosted CI and merge remain pending. Verification used synthetic data only. No application migration or chatbot activation occurred.

**Phase 11.2 — [completed-turn checkpoints](agent-orchestration.md#controlled-postgresql-results) passed independent ChatGPT source review and controlled disposable PostgreSQL verification.** Review found no blocking source defects. The coordinator scenario was added after review. The standalone code remains unmerged and inactive. Migration 004 ran only on disposable databases. The existing chatbot and registry wiring are unchanged.

**Phase 11.1 passed independent ChatGPT source review within the standalone synthetic scope**, according to the verified handover. The approval covers the earlier foundation only. Phase 11.2 changes the handle and executor contracts.

**Phase 10 closed without activation.** [PR #27](https://github.com/24ishan/sentinel-health-agent/pull/27) merged head `fed9a769f1b9dfb1169dc5bb7a67c21e3dc8100d` into `main` at `792c595f7b26d76ee25dc321b81dfa517eb0abfb`. According to the verified handover, PR CI #21 succeeded for that head and main CI #22 succeeded for the merge push. The knowledge registry remains standalone and inactive. Migration 003 remains unapplied to the application database.

**Phase 10.6 — independent ChatGPT implementation review and the [controlled generation-only run](knowledge-registry.md#controlled-answer-results) are complete.** Review found no blocking defects. The probe completed successfully, but only 5 of 15 answerable questions received complete answers. The registry remains inactive.

**Phase 10.6A — [standalone extractive answers](knowledge-registry.md#standalone-extractive-answers) passed independent ChatGPT review.** The patch checksum and all five reconstructed files matched. No blocking defects were identified. Offline tests cover quote provenance and separate outcomes for empty retrieval and explicit abstention.

**Phase 10.5 closed without activation.** [PR #26](https://github.com/24ishan/sentinel-health-agent/pull/26) merged head `0b6eb98` into `main` at `f9d993a`. [PR CI #19](https://github.com/24ishan/sentinel-health-agent/actions/runs/50561804111) succeeded for the PR head and [main CI #20](https://github.com/24ishan/sentinel-health-agent/actions/runs/50562308969) succeeded on the merge push. These hosted checks covered offline gates. Registry retrieval remains standalone and inactive.

**Phase 10.5B2 — [controlled retrieval comparison](knowledge-registry.md#controlled-comparison-results) passed on the separately authorized rerun and received independent ChatGPT approval with no blocking defects.** Dense and hybrid produced identical rankings on 18 synthetic queries. Both achieved primary macro Recall@3 of 1.0000. Phase 10.6 subsequently evaluated generation and abstention with fixed context. Activation remains pending.

**Phase 10.5B1 — [controlled comparison probe](knowledge-registry.md#later-controlled-comparison) passed independent ChatGPT code review.** The reviewed implementation was unchanged for both B2 attempts.

**Phase 10.5A — [frozen retrieval benchmark](knowledge-registry.md#frozen-retrieval-benchmark) and offline scoring passed independent ChatGPT review.** The complete patch and four file hashes matched. Independent reconstruction confirmed the frozen manifest fingerprint.

**Phase 10.4 closed without activation.** [PR #25](https://github.com/24ishan/sentinel-health-agent/pull/25) merged head `0c1f9f9` into `main` at `aad62ee`. PR CI #17 and main push CI #18 succeeded. These hosted checks covered offline quality gates. Dense and hybrid retrieval remain standalone. Live ingestion and retrieval are unchanged.

**Phase 10.4B — [standalone hybrid query orchestration](knowledge-registry.md#standalone-text-queries) passed independent ChatGPT review.** The reviewed cumulative patch checksum and all nine file hashes matched. Review found no blocking defects and confirmed that the dense query contract and cancellation handling were preserved.

**Phase 10.4A2 — [disposable hybrid verification](knowledge-registry.md#disposable-hybrid-verification) passed independent ChatGPT review.** The cumulative patch checksum and all eight file hashes matched. A1 production code and unit tests remained unchanged. No blocking defects were identified. All 7 hybrid and 13 dense PostgreSQL cases passed.

**Phase 10.4A1 — [standalone hybrid reader](knowledge-registry.md#standalone-hybrid-retrieval) passed independent ChatGPT review.** The patch checksum and all seven file hashes matched. No blocking defects were identified. Offline checks covered SQL compilation and mocked execution.

**Phase 10.3 closed without activation.** [PR #24](https://github.com/24ishan/sentinel-health-agent/pull/24) merged head `ac1e2cc` into `main` at `3d6670f`. PR CI #15 and main push CI #16 succeeded. These hosted checks covered the offline gates. Migration 003 remains unapplied on the application database. Live ingestion and retrieval remain unchanged.

**Phase 10.3C2 — [controlled end-to-end retrieval](knowledge-registry.md#controlled-end-to-end-retrieval) passed locally and received independent ChatGPT approval with no blocking defects.** One explicit probe passed in 4.82 seconds on top of `9aec1a0`. Six synthetic PDFs and six queries used 12 embedding attempts. All six expected documents ranked first (MRR 1.000000), with the same top-three results as C1 raw text. This is limited synthetic evidence. No application activation occurred.

**Phase 10.3C1 — the [controlled preprocessing comparison](knowledge-registry.md#controlled-preprocessing-comparison) passed independent ChatGPT patch review and was committed as `9aec1a0`.** Four requests to the existing Ollama adapter produced 24 validated synthetic embeddings in a 15.296-second run including cleanup. Raw text achieved 6/6 top-1 accuracy and 1.000000 MRR. Paired prefixes achieved 5/6 and 0.916667 MRR. These six questions do not establish general quality or settle preprocessing compatibility. No database was used. The raw-text baseline and configuration hashes remain unchanged.

**Phase 10.3B merged without activation.** [PR #23](https://github.com/24ishan/sentinel-health-agent/pull/23) merged head `8a45c1c` into `main` at `52d5be7`. [PR CI #13](https://github.com/24ishan/sentinel-health-agent/actions/runs/50532171006) succeeded for the PR head and [main CI #14](https://github.com/24ishan/sentinel-health-agent/actions/runs/50532380717) succeeded on the merge push. The controlled comparison was separate from hosted CI.

**Phase 10.3B — [standalone query orchestration](knowledge-registry.md#standalone-text-queries) passed offline verification and received independent approval.** Independent ChatGPT patch review found no blocking defects. All 91 focused offline tests passed in 1.22 seconds. Ruff lint and formatting checks passed on both new files.

Phase 10.3B offline verification covered orchestration only, using synthetic embeddings and a mocked reader. No database or model was contacted. Deadlines are cooperative and cannot forcibly stop remote work. The orchestrator cannot guarantee detection of caller cancellation if a dependency explicitly clears its cancellation state. Model-specific query and document preprocessing compatibility and real retrieval quality remain unresolved.

**Phase 10.3A merged without activation.** [PR #22](https://github.com/24ishan/sentinel-health-agent/pull/22) merged head `ba2f808` into `main` at `605fbd5`. [PR CI #11](https://github.com/24ishan/sentinel-health-agent/actions/runs/50441198000) succeeded for the PR head and [main CI #12](https://github.com/24ishan/sentinel-health-agent/actions/runs/50441570394) succeeded on the merge push. These hosted checks covered offline quality gates. Migration 003 remains unapplied on the application database. Live ingestion and retrieval are unchanged.

**Phase 10.3A2 — the [read-time normalization correction](knowledge-registry.md#read-time-normalization-results) passed local verification and received independent approval.** Independent review of the cumulative patch found no blocking defects and confirmed that the original 322 integration test lines were unchanged. With the local correction against `86fa1f1`, all 36 offline reader tests passed in 0.40 seconds and all 13 disposable PostgreSQL cases passed in 4.91 seconds. Focused Ruff lint and formatting checks passed on three Python files.

**Original 10.3A2 defect.** With the reader at `86fa1f1`, 7 tests passed and 4 failed in 4.55 seconds on PostgreSQL 17.8 with pgvector 0.8.1. Scaling either input independently to `1e-30` produced a nonfinite cosine distance. At `1e30` all three distances collapsed to 1. The [original measurements](knowledge-registry.md#disposable-retrieval-verification) and regression assertions are preserved.

**Phase 10.3A1 — [standalone dense retrieval](knowledge-registry.md#standalone-dense-retrieval) passed independent patch review and was committed locally as `86fa1f1`.** All 36 focused offline tests passed in 0.40 seconds. Ruff lint and formatting checks passed on both new Python files. The offline tests compiled the PostgreSQL statement and used synthetic results.

**Phases 10.1–10.2 are merged and closed without activation.** [PR #21](https://github.com/24ishan/sentinel-health-agent/pull/21) merged head `9aa5626` into `main` at `d8410a6`. [PR CI #9](https://github.com/24ishan/sentinel-health-agent/actions/runs/50431090836) succeeded for the PR head and [main CI #10](https://github.com/24ishan/sentinel-health-agent/actions/runs/50431375575) succeeded on the merge push. These runs covered offline quality gates. Migration 003 remains unapplied to the application database. Live ingestion and retrieval remain unchanged. Historical data and the 473 legacy embeddings were untouched.

**Phase 10.2E3B — [controlled Ollama verification](knowledge-registry.md#controlled-ollama-verification) passed locally at `7d55ea8` and received independent approval.** Four synthetic embedding requests took 12.386 seconds including catalog checks and comparison. All six vectors passed registry validation. Each matching cosine rounded to 1.000000 and ranked above all nonmatches (maximum 0.497535). The observed digest was stable. Independent provenance, universal ordering, retrieval compatibility and deployment remain unverified.

**Phase 10.2E3A — the [Ollama embedding adapter](knowledge-registry.md#ollama-embedding-adapter) passed independent patch review and received approval.** All 119 affected offline tests passed in 1.69 seconds (64 adapter and 55 coordinator cases). Focused Ruff lint and formatting checks passed on three Python files. Synthetic clients and mock transport exercised the adapter without a live server. That offline run did not verify model provenance, server ordering or retrieval compatibility. Application wiring is unchanged.

**Phase 10.2E1–E2 — [sequential registry ingestion](knowledge-registry.md#sequential-ingestion) and disposable end-to-end verification passed independent review and received approval, including the provider cancellation correction.** The implementation was committed locally as `f9c5032`. After the correction, all 164 affected offline preparation and registry tests passed, including 53 coordinator tests. Ruff lint and formatting checks passed on the three new Python files. Live upload and retrieval remain unchanged.

**Phase 10.2D — [atomic publication and explicit activation](knowledge-registry.md#atomic-publication-and-explicit-activation) passed independent review and received approval.** The implementation was committed locally as `c5b0e5f`. All 20 offline publication tests and 32 staging regression tests passed in 0.37 seconds. All 17 disposable PostgreSQL publication tests passed in 6.89 seconds. Ruff lint and formatting checks passed on the four affected Python files.

**Phase 10.2C — [chunk staging, lease renewal and completeness checks](knowledge-registry.md#chunk-staging-and-lease-renewal) passed independent review and received approval.** All 32 focused offline tests passed in 0.32 seconds and all 16 disposable PostgreSQL tests passed in 8.80 seconds. Ruff lint and formatting checks passed on the three new Python files. The implementation was committed locally as `95ad483`.

**Phase 10.2B — [registry reservations and retries](knowledge-registry.md#reservations-and-retries) passed independent review and received approval.** The implementation was committed locally as `bcca529`. All 23 focused offline tests passed in 0.30 seconds and all 8 disposable PostgreSQL tests passed in 4.75 seconds. Ruff lint and formatting checks passed on the three new Python files.

**Phase 10.2A — the revised [knowledge registry schema and typed contracts](knowledge-registry.md) passed independent review and were committed locally at `8ec7e23`.** All 20 focused offline tests passed in 0.29 seconds and all 22 disposable PostgreSQL tests passed in 2.39 seconds. Ruff lint and formatting checks passed on the four registry Python files.

**Phase 10.1 — [offline document preparation](../README.md#offline-pdf-preparation)** passed independent patch review with no blocking defects at documentation checkpoint `ed362fb` and was committed locally as `d14a02d` on `feat/document-preparation`. All 16 focused offline tests and both focused Ruff checks passed.

**Phase 9.1A–E is complete.** [PR #20](https://github.com/24ishan/sentinel-health-agent/pull/20) merged controlled alert activation into `main` at `841c42b`. [Hosted CI run #8](https://github.com/24ishan/sentinel-health-agent/actions/runs/50256181212) succeeded on the push to `main` at that commit.

Controlled local activation and shutdown were verified on 18 December 2026 at `4ec48cc`. That exercise covered synthetic data on local infrastructure. Wider deployment remains unverified.

**AI-assisted development workflow — W1 through W5 complete.**

- **W1** established shared repository context and engineering instructions.
- **W2** established Git and agent coordination.
- **W3** added automated quality gates. Hosted [CI](../.github/workflows/ci.yml) run #1 succeeded at `fe4ed81`. That historical result does not establish CI status for the current branch.
- **W4** added three [repository skills](../README.md#repository-codex-skills). All three passed explicit file-based procedural validation in PyCharm. Native discovery remained unavailable after restart. The cause is unknown.

W3.2 verified a clean Python 3.11 installation, `pip check` and 221 passing unit tests locally. After formatting in W3.3, all 54 Python files passed Ruff lint and format checks and all 221 unit tests passed again. See [local verification](../README.md#ci-and-local-verification). Workflow changes do not authorize deployment, database changes or consumer activation.

## Completed work

- **Phases 7 and 8** are complete. The [README](../README.md) describes the application, setup and component layout.
- **9.1A** established stable event identities, alert enrichment state and readers that can display alerts while advice is unavailable.
- **9.1B** added standalone validation and idempotent alert persistence without requiring retrieval or inference.
- **9.1C** added durable rejection handling and a Kafka coordinator with manual acknowledgments, ordered partition processing and recovery tests. PR #17 merged this work.
- **9.1D** added the PostgreSQL enrichment store (D1, `48f1ed8`), independent advice generation (D2, `d5cb07b`) and bounded standalone worker (D3, `dcaa74b`). D4 verified their interaction on fresh and migrated disposable databases. PR #19 merged enrichment. See the [worker contract](alert-persistence-foundation.md#phase-91d-durable-enrichment).
- **9.1E1–E4** covered architecture inspection, isolated configuration (`ab409fb`), independent FastAPI (`80421a8`) and standalone ingestion (`9fb0123`).
- **9.1E5A** prepared explicit simulator configuration and the four-record demo (`f7b55ee`).
- **9.1E5B** assembled FastAPI and both workers in a disposable integration scenario (`4ec48cc`).
- **9.1E6** verified the local schema, ingestion outcome, live enrichment, Streamlit alert history and shutdown. The original publication remains unattributed. See [evidence and limits](alert-persistence-foundation.md#controlled-activation-e6).

## Runtime and activation

FastAPI serves database routes with optional AI and starts no consumer. Standalone ingestion persists abnormal readings before Kafka acknowledgment without AI. Standalone enrichment claims persisted alerts independently. Both workers ran locally on synthetic data. All application processes exited cleanly. Docker infrastructure and remote Ollama remained available. See [configuration and process order](../README.md#6-controlled-startup-and-shutdown).

## Immediate roadmap

1. After publication authorization, create one consolidated Phase 11 commit and PR targeting `main`. Verify hosted CI for the PR head and any subsequent merge push. Keep activation separate.
2. Review [operational follow-up](alert-persistence-foundation.md#operational-follow-up) and outstanding evidence limits before any wider rollout. A restart requires [writer and queue isolation](alert-persistence-foundation.md#writer-and-queue-isolation) and verification of saved positions.

## Long-term direction

Phase 16 remains the planned milestone for the initial completed portfolio release. Sentinel will continue afterward through optional engineering enhancements prioritized by demonstrated need. Keep the current roadmap and introduce abstractions only when an approved task requires them.

## Deployment and verification baseline

Phase 11 consolidated verification used a fresh Python 3.11.14 environment with mcp 2.4.0. Two real stdio tests passed in 4.12 seconds and one combined LangGraph, MCP and disposable PostgreSQL 17.8 test passed in 5.90 seconds. All five owned MCP children exited with code zero. Container and tmpfs cleanup passed. With integration flags disabled, 1,204 unit tests passed in 15.71 seconds. Dependency checks and repository-wide Ruff lint and formatting passed (124 files). This is local synthetic evidence only. The earlier six PostgreSQL cases were not repeated.

Phase 11.3 initial offline verification resolved and installed the development requirements including mcp 2.4.0 in a disposable Python 3.11.14 environment without changing existing pins. Dependency checks passed. The MCP, graph and API lifecycle unit suites passed 118 tests in 3.55 seconds. Ruff lint and formatting checks passed on four files. This covers in-memory tool definitions and injected session doubles only. That earlier run included no PostgreSQL verification or hosted CI.

Phase 11.2 controlled verification passed all six cases in 3.39 seconds on disposable PostgreSQL 17.8. Migration 004, scope checks, lease contention, restart, rollback and coordinated graph execution with synthetic dependencies passed. Writer exit and container and tmpfs disposal were verified. See [evidence and limitations](agent-orchestration.md#controlled-postgresql-results). No application database or live model was involved.

Phase 11.2 focused offline verification passed 86 tests in 0.88 seconds after correcting cancellation cleanup. Ruff lint and formatting checks passed on nine Python files. The tests used real graph execution and scripted SQL responses. The offline run alone did not verify database behavior, migration 004, restart recovery or contention.

Phase 11.1 handover evidence records 97 passing focused offline tests in 2.93 seconds (58 orchestration and 39 lifecycle and reader cases), plus Ruff lint and formatting checks on five Python files. This historical result predates the Phase 11.2 refinements. It establishes no live model, durable database, MCP, hosted CI or activation result.

Phase 10.6 controlled execution on top of `f9d993a` passed once in 62.24 seconds. The approved implementation and frozen inputs were unchanged. The probe verified 18 chat POSTs, 37 catalog GETs and client closure. The model covered 10 of 21 required spans and cited a required source in 12 of 18 verified citations. It falsely abstained six times, produced three incomplete answers and one invalid selection, and correctly abstained on all three unsupported questions. No retrieval, database, embedding or activation was involved. This small synthetic run cannot establish clinical or end-to-end answer quality.

Phase 10.6 generation preparation on top of `f9d993a` passed 29 focused offline tests in 0.47 seconds. Ruff lint and formatting checks passed on the four additional Python files. The installed Ollama client used a synthetic HTTPX transport to check the request schedule, response handling and scoring. No model, embedding or database calls occurred. The benchmark supplies the same six synthetic chunks to every question. It cannot measure retrieval or end-to-end answer quality. The following 10.6A evidence remains applicable to the unchanged service.

Phase 10.6A on top of `f9d993a` passed 310 focused answer, query and dense-reader unit tests in 2.04 seconds. Ruff lint and formatting checks passed on both new Python files. Synthetic chunks and mocked dependencies exercised the answer contract without a database or model. Exact quotation verifies provenance only. Relevance, completeness, answerability and clinical accuracy remain unverified.

Phase 10.5B2 on top of `aad62ee` initially failed in 2.42 seconds during the first catalog request (one GET, zero POSTs). The separately authorized rerun passed in 13.17 seconds on disposable PostgreSQL 17.8 and pgvector 0.8.1 with 24 POSTs, 50 GETs and 18 calls per reader. Both executions verified container and tmpfs cleanup. The rerun verified citations and unchanged registry snapshots. Lexical retrieval matched only Q7–Q9. This small synthetic comparison establishes no general retrieval advantage, clinical accuracy, performance or deployment readiness.

Phase 10.5B1 on top of `aad62ee` passed 85 focused offline cases in 0.55 seconds (40 new and 45 benchmark cases). Ruff lint and formatting checks passed on five Python files. Synthetic requests and mocked readers verified guard behavior, call accounting, paired vector forwarding and failure handling. B1 itself involved no integration execution.

Phase 10.5A on top of `aad62ee` passed 45 focused offline tests in 0.39 seconds. Ruff lint and formatting checks passed on both Python files. Hand-calculated rankings verified scoring and validation only. No reader, database, model or service was exercised. Retrieval quality, preprocessing compatibility, performance and deployment remain unverified.

Phase 10.4B on top of `3d6670f` passed all 249 focused query and reader unit tests in 1.98 seconds. Ruff lint and formatting checks passed on seven Python files. Synthetic providers and mocked readers exercised both query services. PostgreSQL suites were not rerun. End-to-end hybrid behavior, retrieval quality, model-specific preprocessing compatibility, performance and deployment remain unverified. No activation occurred.

Phase 10.4A2 on top of `3d6670f` passed 20 disposable cases in 8.71 seconds on PostgreSQL 17.8 and pgvector 0.8.1. The first database run passed 18 and failed two new display-name expectations in 8.62 seconds. Only test expectations changed before the rerun. The suites used fresh ORM databases, verified container ownership, loopback ports, tmpfs storage and cleanup. Hybrid ranks, citations, extreme magnitudes, publication visibility and unchanged registry and synthetic legacy row versions passed. Separate reads bracketed the publication commit. A commit during an in-flight SELECT was not tested. No live data, migration, model or application integration was exercised. Retrieval quality and performance remain unverified.

Phase 10.4A1 local verification on top of `3d6670f` passed all 158 focused hybrid, dense and query unit tests in 1.10 seconds. Ruff lint and format checks passed on four Python files. No database, model or service was contacted. That offline run did not exercise PostgreSQL. The preceding hosted baseline was main CI #16 at `3d6670f`, before these local changes.

Phase 10.3C2 used the pinned Ollama adapter and a fresh disposable PostgreSQL 17.8 ORM database with pgvector 0.8.1. Six active ready indexes each held one chunk. All 36 distances agreed with the independent Python calculation within `1e-5` (maximum absolute error `1.33460715812e-7`, no near-ties). Citation provenance matched and registry snapshots were unchanged by querying. Client closure, temporary PDF removal and owned container and tmpfs cleanup were verified. No live registry migration or application data access occurred. Model-specific preprocessing compatibility and clinical relevance remain unresolved.

The corrected 10.3A2 run used 13 fresh ORM databases on PostgreSQL 17.8 with pgvector 0.8.1. The original five magnitude cases and two additional dense comparisons passed. Both dense cases returned the nearest eligible result at limit one. Finite precision can still affect close scores. Performance and live corpus behavior remain unmeasured.

The original 10.3A2 run used 11 fresh ORM databases. Each run used its own verified PG17 container with generated credentials, a random loopback port and tmpfs-only data storage. Cleanup was verified. Visibility, compatibility, ordinary ranking, provenance, publication and rollback checks passed. With replacement publication paused before commit, another connection read the complete old generation. A separate read after commit returned the complete replacement. Registry and synthetic legacy snapshots were unchanged by retrieval. No application database, migration, real documents, model or live integration was exercised.

Before the provider cancellation correction, Phase 10.2E2 passed all 5 ingestion tests in 2.69 seconds on disposable PostgreSQL 17.8 with a fresh ORM schema, synthetic PDFs and synthetic ordered vectors. The PostgreSQL suite was not rerun after the correction. The fixture verified container ownership, tmpfs-only storage, random loopback binding and cleanup. A 65-page input exercised batches of 32, 32 and 1. Failed replacement preserved the prior active version. Lost acknowledgment was simulated after commit. Real transport loss, process crashes, live model identity, retrieval compatibility and deployment remain unverified. No application database, existing corpus or migration was used.

Phase 10.2D passed all 17 publication tests in 6.89 seconds on disposable PostgreSQL 17.8 with a fresh ORM schema, synthetic manifests and supplied vectors. The fixture verified isolated container ownership, tmpfs storage, loopback binding and cleanup. Lost acknowledgment was simulated after real commits. Actual transport loss and process crashes remain untested. Activation checks stored structure without an original manifest. No application database, migration, real model, reader or deployment was exercised.

Phase 10.2C passed all 16 staging tests in 8.80 seconds on disposable PostgreSQL 17.8 using a fresh ORM schema, synthetic manifests and supplied vectors. The fixture verified container ownership, tmpfs-only storage, a random loopback port and cleanup. Tests included lease expiry during blocked renewal and reset. No migration, application data, real PDF, model, publication or live reader was exercised. Completeness does not establish embedding provenance or retrieval quality.

Phase 10.2B passed all 8 reservation tests in 4.75 seconds on disposable PostgreSQL 17.8 with a fresh registry ORM schema. The fixture verified container ownership, random loopback binding, generated credentials, tmpfs storage and cleanup. Lost acknowledgment was simulated after commit. No live migration, application database, real corpus, model or deployment was exercised.

On the existing application database, **migrations 001 and 002 are applied and verified. Do not rerun either migration.** Fresh ORM schema creation and disposable integration runs do not establish deployment status. Consult the [migration and recovery notes](alert-persistence-foundation.md#deployment-and-recovery) before planning any database work.

**Migration 003 was exercised only on disposable PostgreSQL 17.8.** After correcting an ORM numeric default discrepancy, all 22 registry integration tests passed in 2.39 seconds. Fresh ORM and migration schemas matched. Checks covered constraints, identity guards, rollback and preservation of three synthetic legacy rows. The fixture verified unique container ownership, tmpfs-only data storage, a random loopback port, generated credentials and cleanup. No application database, legacy corpus or model was accessed. This run does not verify live data or deployment.

E6 ended with 2 patients, 2 histories, 129 legacy alerts, one completed alert, one durable rejection, 473 embeddings and zero queued jobs. The controlled group was empty at offset 4 with zero lag. This records a local exercise only.

E5B on `f7b55ee` plus the local scenario recorded **1 passed in 7.23 seconds**. Real disposable PostgreSQL and Kafka exercised persistence, acknowledgment ordering and restart. In-process API history showed the same alert before and after mocked enrichment. No deployment, live AI or hosted CI verification.

E5A on `9fb0123` plus local simulator and test changes recorded **392 offline unit tests passed, 0 failed, 0 skipped**. No integration run or hosted CI result for E5A.

D4 on `dcaa74b` plus local test and documentation changes recorded **463 passed, 0 failed, 0 skipped** across 332 offline unit, 112 disposable PostgreSQL and 19 disposable Kafka tests. The 20 combined enrichment cases are included in the PostgreSQL total. See [verification evidence and limits](alert-persistence-foundation.md#phase-91d-verification). No live Ollama, application infrastructure or deployment was exercised.

For engineering rules, approvals and session startup, follow [AGENTS.md](../AGENTS.md).
