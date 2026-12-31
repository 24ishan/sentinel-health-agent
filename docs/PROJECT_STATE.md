# Sentinel Health Agent project state

Sentinel monitors synthetic patient vitals from Kafka, stores clinical alerts in PostgreSQL and presents them in Streamlit. The backend uses retrieval-augmented generation (RAG) and local models for advice. The reliability goal is to preserve an alert even when retrieval or inference is unavailable.

## Current milestone

**Phase 15 is merged and complete within its approved synthetic demonstration scope.**
On 31 December 2026 [PR #33](https://github.com/24ishan/sentinel-health-agent/pull/33)
merged `feat/operational-readiness` into `main` at `bc3b21b`.
Both [hosted CI runs](#phase-15-hosted-verification) passed.
[Phase 16](#long-term-direction) remains planned and has not started.

**Batch 3 presentation.** The [Operations inspection](operations.md#phase-15-inspection)
covers the polished timeline, ranks, model statistics and historical comparisons.
Owner confirmations below cover the earlier presentation. The revised layout
has offline Streamlit coverage only. No retained activation was repeated.

**Final offline regression.** 2,169 distinct passes and six gated skips across
the unit suite and the attempt, staff and Ollama verification modules.
The sandbox stalled in the event loop after 459 passes. The remaining collection
ran outside the sandbox with the same offline controls (1,705 passes, six
skips and five failures). The legacy gateway job double lacked the optional
`measurements` field. With the disabled-mode default supplied, all five
failed cases passed on focused recheck. No production change or assertion
change was needed. Ruff lint and format, environment dependency consistency
and both static Compose profiles passed.

**Batch 2 · [Gate 4 execution and visual verification complete](operations-activation.md#batch-2-controlled-activation).**
On 31 December 2026 one normal enrichment claim completed with two ranked
cosine distances, 496 prompt tokens and 39 output tokens reported by
`llama3.2:latest`. Worker retrieval took 7,763.400 ms and generation took
20,864.920 ms. The worker drained with exit 0. Final totals were 132 alerts
(129 legacy, three completed), three rejections, two durable attempts,
one details row and two hit rows. No queued work remained. Kafka stayed
inactive at offset 8 with zero lag. The owner confirmed the completed
Operations timeline, both ranked distances, model name, token counts and
worker and provider timings. Clinical quality remains unassessed.
Do not repeat publication or inference.

**Batch 2 · Gate 3 verified.**
The owner confirmed Gate 2. On 31 December 2026 one new four-record batch
advanced the controlled partition from 4 to 8. Ingestion drained successfully
with zero lag. One new pending alert and one rejection brought totals to
132 alerts and three rejections. Original rows and sequence progression
were verified. This was the pre-inference checkpoint.

**[AI observability](operations.md#ai-execution-details) offline evidence.**
On 31 December 2026 the combined local run passed **196 tests in 4.88s**.
Two gated PostgreSQL/visual tests skipped. Ruff lint and formatting passed
on 12 Python files. The protected explorer supports optional top-two cosine
distances, opaque chunk references and final Ollama response statistics.
The historical view now exposes 18 scripted candidate cases checked against
the Phase 14 scoring contract. Clinical responses remain unassessed.
[Migration 008](../migrations/008_alert_attempt_details.sql) was **applied once
and independently verified** on the retained synthetic database on 31 December
2026. [Gate 1](operations-activation.md#batch-2-controlled-activation) followed
the DBeaver disconnect, successful quiescence checks, protected backup and
isolated restore. All seven original table fingerprints and four sequences
matched after migration. Both new tables and the queue were empty. No live
008 measurements or new browser results were established at this gate.

**Owner-reported [disposable 008 verification](operations.md#postgresql-gate) passed
on rerun.** PostgreSQL **17.8**, **1 passed in 2.22s**, cleanup verified.
The optional scripted visual demonstration was skipped. This verifies the
disposable path only. Retained DDL was authorized separately.

**Initial disposable 008 failure.**
At [test_attempts_postgres.py:159](../tests/integration/test_attempts_postgres.py#L159),
the completed attempt returned `(True, 2, True, True)` against the stale
expectation `(True, 1, True, True)`. The scripted retry returns two documents.
The assertion now requires exactly two and retains all three timestamp and
duration checks. The initial run stopped before the remaining assertions.

**Batch 1 closed · [normal execution](operations-activation.md#normal-enrichment-result).**
On 29 December 2026 one traced worker claim completed the sole new alert.
The owner screenshot confirmed Attempt 1 COMPLETED, three OK stages,
two documents, **5,768.353 ms** retrieval and **20,756.276 ms** generation.
Final retained state was **131 alerts** (129 legacy, two completed), two
rejections, two lifetime claims, one durable 007 attempt and zero queued
jobs. The inactive group held committed offset 4, end 4, lag 0. Preserve
that trace. Do not replay, re-embed or infer missing scores or token counts.

**Durable [enrichment attempt correlation](operations.md#durable-attempt-correlation)
is implemented and off by default.** [Migration 007](../migrations/007_alert_enrichment_attempts.sql)
was applied once to the retained synthetic database on 29 December 2026.
[Gate 2A](operations-batch1.md#gate-2a-migration-007) confirmed the committed
schema, owner privileges, zero attempts and unchanged original rows and
sequences. The worker and protected explorer each require explicit opt-in.
Gate 2A performed no backfill or application activation. The original focused offline run
passed **180 tests in 3.52s**. Ruff lint and format checks passed on nine Python
files. Both gated tests skipped before fixture setup. These checks use
synthetic backends, transaction doubles, SQL compilation and Streamlit AppTest.

**Owner-reported [Migration 007 verification](operations.md#postgresql-gate).**
PostgreSQL **17.8**, **1 passed in 2.26s**, disposable container and tmpfs
cleanup verified. Two scheduled claims produced one winner. The test does
not force overlapping row locks, so simultaneous lock contention remains
unverified. The scripted visual check remains separately gated.

**[One-shot LAN Ollama demonstration](ollama-attempt.md#verified-result) verified.**
Focused offline verification passed **103 tests in 2.45s** including the
mock transport, worker and protected explorer. The dedicated probe skipped
before setup in offline mode. Ruff lint and format checks passed on six files.
In the separately approved run, the owner reported both pinned catalogs
verified, three model POSTs, two retrieved documents and one completed
attempt. Retrieval took **176.575 ms**, generation **20,160.444 ms** and
source event to saved enrichment **20.380750 seconds**. The owner screenshot
confirmed the execution timeline only. Final pytest **1 passed in 716.40s**,
graceful API shutdown and disposable cleanup verified. Retrieval relevance
and answer quality remain unobserved. This fixture bypassed Kafka and used
a bounded backend with the real worker processing slot.

**[Batch 1 retained preflight and restore](operations-batch1.md) verified
on 29 December 2026.** PostgreSQL 17.8 and pgvector 0.8.1 matched. A protected
backup restored in an isolated tmpfs container. Six tables and four sequences
matched. Ownership, grants, indexes and constraints were checked, including
three equivalent array casts. Cleanup was verified. E6 data counts and the
empty queue held. All 473 vector rows carry the tracked PDF hash. Their
original embedding model digest remains unknown. The application uses the
database owner superuser role.

**[Gate 2B](operations-batch1.md#gate-2b-new-topic-and-initial-offset) verified
on 29 December 2026.** The owner approved one new topic and initial offset
after the old group position disappeared. Kafka assigned topic ID
`ISBdFMMRSJac_mK3xfwgtw` to `sentinel-vitals-traced-20261229-0bd61c371dd7`.
Partition 0 had earliest, end, committed offset and lag all zero. Group
`sentinel-alert-ingestion-v1` had no active members. The previous E6 topic
ID, end offset 4 and rejection record were preserved. No application workers,
publication or model calls occurred during Gate 2B.

**[Normal application and ingestion launch](operations-activation.md#launch-readiness-record)
verified on 29 December 2026.** After the initial interactive failure, the
approved retry passed API and database readiness. Both protected reads
returned 403 without a credential. Streamlit was healthy. One ingestion
member held the new partition 0 at committed 0, end 0 and lag 0. Publication
and inference were outside this approval. This records the launch state only.

**The [Operations workspace](operations.md) includes a tracked alert explorer.**
The opt-in FastAPI host serves protected workflow snapshots alongside aggregate
counts. The ordinary API and Compose omit these reads. The explorer passed
13 offline checks using synthetic data before the timeline change. The
owner confirmed the retained baseline overview and one tracked completed
alert without recorded attempt history.

**[Controlled publication](operations-activation.md#controlled-publication-result)
verified on 29 December 2026.** One approved four-record simulator run
produced one new pending alert and one new rejection. The exact abnormal
replay shared the event UUID and produced no duplicate. Ingestion drained
and exited 0. The inactive group held committed offset 4, end 4 and zero lag.
The snapshot showed 131 alerts, two rejections and no 007 rows. All original
table fingerprints matched. Do not republish. The owner confirmed current
model pins and capacity. Legacy embedding provenance remains unverified.
This was the pre-inference checkpoint. The completed run is recorded above.

**Operations foundation verification.** The focused Operations, dashboard
and API lifecycle suites previously passed **56 tests in 4.09s** with integration
gates disabled. The owner subsequently confirmed that the historical benchmark
interface rendered and the live PostgreSQL overview showed **130 alerts**
(129 legacy, 1 completed), **0 waiting or retrying**, **1 enrichment attempt**
and **1 ingestion rejection**. Incorrect credentials were rejected and the
previous successful snapshot disappeared. These counts describe that observation
only. They establish no individual stage durations or quality scores.

**Phase 15.3 is closed within the standalone synthetic onboarding scope.**
The [onboarding endpoint and form](staff-onboarding.md) passed 35 focused
offline checks, included in 268 passing checks with authentication,
authorization and demo regressions. The owner reported **2 passed, 1 deselected
in 2.08s** on PostgreSQL 17.8 using the [controlled procedure](staff-onboarding.md#controlled-postgresql-verification).
Disposable container and tmpfs cleanup were verified. The separately gated
[visual demonstration](staff-onboarding.md#visual-verification) was excluded.
The owner subsequently confirmed all four browser scenarios passed, covering
an incorrect phrase, viewer creation, a conflicting role and monitor creation.
The terminal closed early, leaving the final automated no-patient-grants and
ownership assertion unconfirmed for that visual run. Subsequent `ss` and
`docker ps` checks found no listener on port 8767 or matching disposable
containers. No visual pytest pass is claimed. No clinical routes, existing
database or external accounts changed during onboarding.

**Phase 15.2 passed the bounded local Compose restart demonstration.**
Phase 15.1 passed independent source review. The initial synthetic smoke run,
owner visual inspection and cleanup completed separately. The [100-record
run](compose-demo.md#controlled-restart-results) verified recovery of a backlog
of 50 after a graceful ingestion-only restart. All 40 expected pending alerts
and 10 rejections reconciled. Final lag was zero before disposal. This is
local evidence on the operational-readiness branch, with no crash, in-flight
replay, capacity, hosted CI or application deployment claim.

**Phase 14 is merged and complete within its standalone synthetic evaluation scope.**
[PR #32](https://github.com/24ishan/sentinel-health-agent/pull/32) merged
`feat/evaluation-regression` into `main`. Both [hosted CI runs](#phase-14-hosted-verification)
passed. Scripted results do not establish live-model quality or clinical
accuracy. External observability remains deferred. No application activation occurred.

**Phase 14.4 passed independent ChatGPT final source and artifact review**
with no blocking defects. The approved nine-file patch against `8320aeb`,
before the PR readiness documentation update, has SHA-256
`d8b3be6f6d92a1feecfcc506af6c6b48beec8342c131fe631b546463e4412654`.

Comparisons require closed runs and a terminal result for every case.
The [compatibility review](knowledge-registry.md#observability-compatibility-review)
recommends retaining local evaluation and deferring external tooling.
The [full offline regression](#phase-144-final-offline-verification) passed.

**Phase 14.3 passed independent ChatGPT artifact and scripted demonstration
review.** The approved nine-file patch against `8320aeb` has SHA-256
`ed52b30e0dcc28c7cf30c7757e2bf87f55efeb3ec2408678db39878fdba6071e`.
The [composed demonstration](knowledge-registry.md#scripted-composed-evaluation)
compares two scripted runs over the 18 frozen questions. The [local results](#phase-143-local-verification)
exercise failure attribution and regression reporting without measuring a live model.

**Phase 14.2 passed independent ChatGPT source and artifact review.** The
[local trace](knowledge-registry.md#local-evaluation-tracing) collects bounded
stage metadata in memory. The approved six-file patch against `8320aeb` has SHA-256
`8e5f8f19e8d53e12a650ba3b3f6d4943d4c01a4a182fc6193b1ecb9ae8be0868`.

**Phase 14.1 passed independent ChatGPT source and artifact review.** The
[evaluation contract](knowledge-registry.md#evaluation-contracts-and-datasets)
reuses the frozen Phase 10 cases and separates retrieval-only and fixed-context
baselines. The reviewed four-file patch against `8320aeb` has SHA-256
`0e487650e93bf0e0a235e8610d5e09047faa09adff09bdb02758dd7f2a6a93e7`.

**Phase 13 is complete and merged.** [PR #31](https://github.com/24ishan/sentinel-health-agent/pull/31)
merged the [model gateway](model-gateway.md) and standalone [public FAQ cache](public-cache.md)
from `feat/model-gateway` at `1c06ebf5d0dcb54f5debe2d5901bb95da12f48c4`
into `main` at `8561fe6e6e0e7f89cabb8a94874019b16480e9ae`.
[Hosted CI and the final offline regression](#phase-13-verification) passed.
Legacy gateway adoption remains disabled by default. The cache remains
disconnected from application routes. No application migration or deployment occurred.

The [controlled comparison](cache-verification.md#revised-controlled-results)
produced 16/16 valid measured outputs. All four hits were exact. Scripted
vectors demonstrated semantic reuse, but live embeddings produced no semantic
hits at the fixed 0.95 threshold. The small synthetic workload does not
establish clinical accuracy, production performance or monetary savings.

**The [integrated backend demonstration](integrated-backend-demo.md#controlled-result) is complete within its controlled synthetic scope.** The project owner ran the approved scenario once. [PR #30](https://github.com/24ishan/sentinel-health-agent/pull/30) merged head `bd195cbb0b3e08df0b12b6c1f3bb53443f1fee15` into `main` at `a8bdceaae69724efa7a9c485713e411cc12ddf0d`. Both [hosted CI runs](#integrated-demonstration-hosted-verification) passed. The application and its advice publication path are unchanged.

**[Part B1, local report viewer](integrated-backend-demo.md#local-report-viewer) passed independent ChatGPT review.** Review confirmed SHA-256 `6c215c4bc35061ae601ac2ebe9b617991995ef1e08c0eeb83446ae97e77a4894`, all seven blob-index pairs, reverse applicability, unchanged Part A Python files, the viewer and a fresh 19-stage report. The local viewer cannot start a scenario or contact the application.

**[Integrated backend demonstration, Part A](integrated-backend-demo.md) passed independent ChatGPT implementation and artifact review with no blocking defects.** The offline host links a synthetic alert to an authorized conversation and a separate private review decision. Broker delivery, persistent storage and live MCP transport remain outside this rehearsal.

**Phase 12 is complete within the standalone synthetic scope.** [PR #29](https://github.com/24ishan/sentinel-health-agent/pull/29) merged head `63d28f554dcae3cfb1d9e03dd237d11c94f89571` into `main` at `9375fa020f2d223692da7ff0c0585de794e332d8`. Both [hosted CI runs](#phase-12-hosted-verification) passed. Application activation remains pending. The [security boundaries](../README.md#standalone-security-boundaries) are separate from the live API and enrichment worker. The application changes reduce sensitive diagnostic logging. They leave response and advice publication contracts unchanged.

**Phase 12.6B passed independent ChatGPT artifact and evidence review with no blocking defects.** Review verified SHA-256 `53d555fcd1f185fadc191a410f9f9c82976e58a0ee7ef78a29278ed5ccc48f2e`, all 49 paths and blob-index pairs, two documentation-only changes, 47 unchanged sections, reverse applicability, whitespace and an empty staged diff. The reviewer did not repeat [Codex’s single PostgreSQL run](authentication.md#controlled-combined-results). The 13-request scenario used extractive output. The four demo cases retain free-text compatibility.

**Phase 12.6A passed independent ChatGPT implementation and artifact review with no blocking defects.** Review verified SHA-256 `a227efba3162dec4a1e53ffcffe966dc30697e75920e3f56a661d0b26c30fafc`, all 49 paths and blob-index pairs, the six-file delta from Phase 12.5C, 43 unchanged sections, reverse applicability, whitespace and an empty staged diff. Codex ran the [389 offline tests](#deployment-and-verification-baseline) separately.

**Phase 12.5C — [targeted diagnostic privacy](alert-persistence-foundation.md#targeted-diagnostic-privacy) passed independent ChatGPT implementation and artifact review with no blocking defects.** Review verified SHA-256 `5e6558596c5e1017ce8474b0bbe48ef514989f18ec00c4942a0539c36ccfd0a7`, all 49 paths and blob-index pairs, the ten-file delta from 12.5B, reverse applicability, tracked whitespace checks and an empty staged diff. Codex ran the [25 offline tests](#deployment-and-verification-baseline) separately. Application responses and alert publication behaviour are unchanged.

**Phase 12.5B — [standalone synthetic advice review](alert-persistence-foundation.md#standalone-synthetic-advice-review) passed independent ChatGPT implementation and artifact review with no blocking defects.** Review verified the SHA-256 checksum, all 41 paths and blob-index pairs, reverse applicability, four-file delta, whitespace and empty staged diff. Codex ran the offline tests separately. Durable review, authoritative reviewer permissions and application integration remain pending. The in-memory gate keeps pending text private and releases only the exact current candidate after an authorized approval. It runs on one event loop. Human review is inactive in the application.

**Phase 12.5A — [standalone turn audit metadata](agent-orchestration.md#standalone-turn-audit-metadata) passed independent ChatGPT implementation and artifact review with no blocking defects.** Review verified SHA-256 `33d914325e5276db0179f22336c276bb8c5e747ca92e0dad7947b0a413b7c84f`, all 38 paths and blob-index pairs, reverse applicability, the four-file delta, whitespace and an empty staged diff. Codex ran the [offline tests](#deployment-and-verification-baseline) separately. The projection is in memory only, with no persistence or runtime integration. Human review, durable audit recording and security accountability remain open.

**Phase 12.4 closed within the standalone synthetic scope.** Existing [deterministic routing, authorization and tool argument checks](agent-orchestration.md#routing-and-invocation) constrain dispatch. Phase 12.4A validates tool-result and final-answer text integrity. Phase 12.4B extends structural checks to messages and history. Phase 12.4C lets a trusted host require a unique verbatim excerpt from current-turn evidence. This verifies textual provenance only. Application wiring and the browser demo are unchanged.

**Phase 12.4C — [host-selected current-turn extractive answers](agent-orchestration.md#host-selected-answer-mode) passed independent ChatGPT implementation and artifact review with no blocking defects.** Review verified SHA-256 `988045b7d4749d95d836f669d66da7ed1c2f6c402516582f2b35b82c9ba1a696`, all 36 paths and blob-index pairs, reverse applicability, the eight-file delta, whitespace and an empty staged diff. Codex ran the [offline tests](#deployment-and-verification-baseline) separately.

**Phase 12.4B — [standalone message and history text integrity](agent-orchestration.md#message-and-history-text-integrity) passed independent ChatGPT implementation and artifact review with no blocking defects.** The review verified the SHA-256 checksum (`2ecef44177c75f3bde1aa4373b1b220cb6443cc6c7147196d0ffeb3bb7377f67`), all 34 paths and blob-index pairs, reverse applicability, six-file delta, whitespace and empty staged diff. Codex ran the [offline tests](#deployment-and-verification-baseline) separately. The command grammar, authorization and checkpoint ownership remain unchanged.

**Phase 12.4A — [standalone tool-result and final-answer text integrity](agent-orchestration.md#tool-result-and-final-answer-text-integrity) passed independent ChatGPT source and artifact review with no blocking defects.** Review confirmed the checksum, all 34 paths and blob pairs, reverse applicability, six-file delta and empty staged diff. Codex ran the offline tests separately. No application wiring or activation changed.

**The [local synthetic security demo](authentication.md#local-synthetic-security-demo) is complete.** Independent ChatGPT review of the cumulative patch and demo source found no blocking defects. The user confirmed all four browser scenarios and server shutdown. The earlier screenshot independently confirmed the forbidden-history result only. No production route changed.

**Phase 12.3C — [combined security verification](authentication.md#controlled-combined-results) passed independent ChatGPT source review with no blocking defects and passed controlled PostgreSQL verification before extraction of the shared test probe.** All 11 requests met the expected security boundaries. No application routes or application database changed.

**Phase 12.3B — [external identity bindings and standalone FastAPI dependency](authentication.md#controlled-postgresql-results) passed independent ChatGPT source review with no blocking defects.** All four disposable PostgreSQL cases passed on the unchanged reviewed implementation. Migrations 005 and 006 ran only on fresh synthetic databases. Existing routes and the application database remain unchanged.

**Phase 12.3A — [standalone JWT authentication and identity resolution](authentication.md) passed independent ChatGPT source review with no blocking defects.** The incoming cumulative patch matched SHA-256 `c85e505ca4d2a508b56aa283a663024a748660781febca9d09b38f4b94e331c3` and all 19 files. The approval covers the earlier synthetic boundary only.

**Phase 12.2 — [standalone PostgreSQL authorization reader](authorization.md#controlled-postgresql-results) passed independent ChatGPT source review and controlled disposable verification.** Review found no blocking defects. Migration 005 ran only in fresh synthetic databases. No authentication, application migration or activation occurred.

**Phase 12.1 passed independent ChatGPT source review with no blocking defects.** The handover verified patch SHA-256 `32827512650415c72168cc538e89fda960f3070409beb6ee79edf94ec16cc590`, all eight baseline and working-file hashes, reverse applicability and preservation of Phase 11 contracts. That approval covers the earlier [standalone authorization foundation](authorization.md) only.

**Phase 11 closed without activation.** [PR #28](https://github.com/24ishan/sentinel-health-agent/pull/28) merged head `9fb937ab0bd27661bb75f232b45b77252d1a3636` into `main` at `fb17052562e337983bf437c63f43ce28f8ee2a13`. The verified handover records successful PR CI #23 for the head and main CI #24 for the merge push. The standalone orchestrator and Phase 10 knowledge registry remain inactive in the application runtime. Neither migration 003 nor 004 was applied to the application database.

Independent ChatGPT review approved the consolidated changes for PR preparation following [controlled standalone verification](agent-orchestration.md#controlled-phase-11-results). Phase 11.3 passed independent ChatGPT source review within the standalone synthetic scope. The live cancellation and combined tests were added subsequently. Verification used synthetic data only. No application migration or chatbot activation occurred.

**Phase 11.2 — [completed-turn checkpoints](agent-orchestration.md#controlled-postgresql-results) passed independent ChatGPT source review and controlled disposable PostgreSQL verification.** Review found no blocking source defects. The coordinator scenario was added after review. Migration 004 ran only on disposable databases. The existing chatbot and registry wiring are unchanged.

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

FastAPI serves database routes with optional AI and starts no consumer. Standalone ingestion persists abnormal readings before Kafka acknowledgment without AI. Standalone enrichment claims persisted alerts independently. Both workers ran locally on synthetic data. Both Batch 2 workers drained. A later [shutdown check](operations-activation.md#batch-2-controlled-activation) found no application processes or API/dashboard listeners. Infrastructure availability was not rechecked. See [configuration and process order](../README.md#6-controlled-startup-and-shutdown).

## Immediate roadmap

1. Require separate approval before repeating the controlled demonstration or the disposable security scenario, implementing durable human review or integrating the standalone controls into the application.
2. Before activation, resolve provider compatibility, key distribution and rotation, token replay and online revocation. Address separate authentication and authorization statement snapshots, in-flight identity, membership and patient-grant revocation, and [conversation invalidation and outstanding-turn fencing after revocation and regrant](authorization.md#read-consistency-and-revocation). Guardrails, human oversight, audit and privacy, clinical correctness and application activation readiness remain open.
3. Review [operational follow-up](alert-persistence-foundation.md#operational-follow-up) and outstanding evidence limits before any wider rollout. A restart requires [writer and queue isolation](alert-persistence-foundation.md#writer-and-queue-isolation) and verification of saved positions.

Third-party logging, tracing, SQL parameters, application responses, historical logs, access controls, retention and disclosure policies still require review. Durable security auditing, accountability and lifecycle audit delivery remain outstanding. The enrichment worker can make structurally valid clinical advice available through alert history without a human decision. Neither the audit projection nor the standalone review gate changes these paths.

## Phase 12 roadmap

The project owner recovered the agreed scope from `Sentinel_Phase_10_Closure_and_Interview_Reference(1).md` and the Phase 10.3 handover. The original wording is “Authentication/RBAC, patient scope, input/tool/output guardrails, human review, audit/privacy.”

| Checkpoint | Approved planning sequence |
| --- | --- |
| 12.1 | Trusted identity, role capabilities, patient authorization and immutable Scope construction |
| 12.2 | Persistent identity, membership and patient-access records |
| 12.3 | Authentication and trusted request identity resolution |
| 12.4 | Input, tool and output guardrails |
| 12.5 | Human review, audit and privacy |
| 12.6 | Combined security verification and controlled activation readiness |

Before application activation, require instruction and data separation, model-adapter transport limits, structured disclosure and data minimization, adversarial evaluation with a real model and explicit enforcement of an approved output policy. Semantic prompt-injection resistance, privacy, factual accuracy and clinical correctness remain unresolved. Readiness does not authorize activation.

## Phase 15 scope boundaries

- Phase 15 staff onboarding remains limited to the standalone synthetic demonstration.
- Local Operations reuses the dashboard for aggregate metadata, protected attempt details and historical case review. External monitoring, clinical security integration and activation of dormant AI components remain outside this checkpoint.

Phase 15 closure does not authorize wider deployment or activation of standalone controls.

## Long-term direction

Phase 16 remains the planned milestone for the initial completed portfolio release. Sentinel will continue afterward through optional engineering enhancements prioritized by demonstrated need. Keep the current roadmap and introduce abstractions only when an approved task requires them.

## Deployment and verification baseline

### Phase 15 hosted verification

GitHub confirmed PR #33 merged. Before this documentation update, local
`main` and `origin/main` matched the merge commit and the working tree was
clean. Git history confirmed the feature head as the second parent.

| Event | Revision | Successful run |
| --- | --- | --- |
| PR #33 feature head | `fe7cb589cff033369789463831854c563458cd5f` | [PR CI #37](https://github.com/24ishan/sentinel-health-agent/actions/runs/52914738656) |
| Merge push to `main` | `bc3b21bedce5ef8157ef9b194f76ba8c722537d1` | [Main CI #38](https://github.com/24ishan/sentinel-health-agent/actions/runs/52916347236) |

Both runs passed the Ruff and Unit tests jobs, including formatting,
static Compose validation and dependency consistency checks. The qualified
[local regression result](#current-milestone) and controlled runtime
evidence are separate from these hosted checks.

### Phase 14 hosted verification

The project owner confirmed both hosted CI results.

| Event | Revision | Successful run |
| --- | --- | --- |
| PR #32 feature head | `d525bcf139bafa7f86a7c31c8ae629ed549c815c` | PR CI #34 |
| Merge push to `main` | `708d9c72dfba5180e23cc4d50eff3621dbcdfb2e` | Main CI #35 |

Before this closure update, local `main` and `origin/main` matched the merge
commit and the working tree was clean. Git history confirmed the feature
head as the second parent of the merge.

### Phase 14.4 final offline verification

On the cumulative local changes based on `8320aeb`, **1,965 unit tests passed
in 21.01 seconds** with zero failures or skips. The initial sandboxed attempt
was interrupted after 444 passes in 81.87 seconds while waiting in the event
loop. A separate 20 ms thread wake-up check took 601 ms against a 600 ms
timeout. The same offline command completed outside that sandbox. The 15
focused composed tests also passed in 0.77 seconds. Repository-wide Ruff
0.15.4 lint passed and all 181 files passed formatting checks.

The retained Python 3.11.14 environment passed dependency consistency checks.
All eight integration, cache and evaluation gates were disabled. The full
suite used these process-local settings from the repository root.

```sh
env -u OLLAMA_API_KEY -u OLLAMA_HOST -u SENTINEL_PROBE_ENDPOINT \
  -u LANGSMITH_API_KEY -u LANGCHAIN_API_KEY -u LANGSMITH_ENDPOINT -u LANGCHAIN_ENDPOINT \
  LANGSMITH_TRACING_V2=false LANGFUSE_TRACING_ENABLED=false RAGAS_DO_NOT_TRACK=true DO_NOT_TRACK=1 \
  STREAMLIT_BROWSER_GATHER_USAGE_STATS=false PYTHON_DOTENV_DISABLED=1 LANGSMITH_TRACING=false \
  LANGCHAIN_TRACING=false LANGCHAIN_TRACING_V2=false OTEL_SDK_DISABLED=true \
  SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
  SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 SENTINEL_RETRIEVAL_EVALUATION=0 SENTINEL_ANSWER_EVALUATION=0 \
  ../.sentinel-phase12-venv/bin/python -B -m pytest -q -p no:cacheprovider tests/unit --tb=short -ra
../.sentinel-phase12-venv/bin/ruff check .
../.sentinel-phase12-venv/bin/ruff format --check .
```

### Phase 14.3 local verification

On the cumulative branch based on `8320aeb`, **457 focused offline tests
passed in 3.08 seconds**. Ruff lint and format checks passed on seven Python
files. All eight integration, cache and evaluation gates were off. The
original Phase 10 manifests and scoring helpers are unchanged.

The scripted candidate returned 50 stage records versus 54 for the reference.
Fourteen answerable rankings yielded Recall@1 of 8/14, Recall@3 of 11.5/14
and MRR of 0.750. Six of 13 evaluated answerable cases were complete,
9/18 required spans were covered and 8/11 verified citations were relevant.
Two of three unsupported cases correctly abstained. Q9 timed out during
generation and Q11 failed during retrieval by design. The paired joint result
changed from 15/16 to 8/16. Local Markdown and JSON reports remained outside
Git and the JSON reproduced the Markdown. These examples exercise the
scoring logic only. No model, database or service was contacted.

### Phase 14.2 local verification

On the cumulative branch based on `8320aeb`, **197 focused offline tests passed
in 1.20 seconds** across trace, evaluation contract, turn audit, gateway
accounting and gateway execution suites. An intermediate run had one failure
after adding the fallback flag. The exact field allowlist test was updated
to include that boolean. Ruff lint and formatting passed on both new Python
files. All eight integration, cache and evaluation gates were off. No live
inference, database access or trace export occurred.

### Phase 14.1 local verification

On top of `8320aeb`, **158 focused offline tests passed in 0.90 seconds**
using Python 3.11.14. The contract, retrieval scoring, paired reader rehearsal
and fixed-context answer suites ran with all six integration and cache gates
and both evaluation gates disabled. Ruff 0.15.4 lint and formatting checks
passed on both new Python files. No inference, database or controlled probe
ran. The historical retrieval and generation measurements are unchanged.

### Phase 13 verification

The project owner confirmed that **Unit tests** and **Ruff** passed in
both hosted CI runs.

| Event | Revision | Successful run |
| --- | --- | --- |
| PR #31 | `1c06ebf` | PR CI #31 |
| Push to `main` | `8561fe6` | Main CI #32 |

Local `main` and `origin/main` matched the merge commit with a clean
working tree before documentation synchronization.

After [legacy client credential isolation](model-gateway.md#legacy-runtime-composition),
**1,892 offline unit tests passed in 18.60 seconds** with all six gates off.
The new regression reproduced ambient authorization before the fix and
verified its absence on first and repeated mocked text, chat and embedding
requests afterward. Ruff lint and formatting passed across 174 files.
Recheck credential isolation and client lifecycle when upgrading LangChain
or Ollama. Combined timing validation for manually assembled
[accounting records](model-gateway.md#accounting-boundary) remains a separate
follow-up. No live comparison was repeated after credential hardening.

Before hardening, on the working tree based on `61190347ede04cad117f6479058242d4f493c5f4`,
**1,891 offline unit tests passed in 18.56 seconds** in the retained Python
3.11.14 host environment with all six gates disabled. A sandbox attempt stalled
and timed out where local socket pairs were denied. No code workaround was
used. Ruff 0.15.4 lint and formatting passed across 174 files. Dependency
consistency passed.
See the [failed experiment](cache-verification.md#historical-evidence) and
[revised results](cache-verification.md#revised-controlled-results) for
the separate disposable and model verification evidence.

### Integrated demonstration hosted verification

The **Ruff** and **Unit tests** jobs passed in both GitHub Actions runs.

| Event | Revision | Successful run |
| --- | --- | --- |
| PR #30 | `bd195cb` | [PR CI #28](https://github.com/24ishan/sentinel-health-agent/actions/runs/50977963389) |
| Push to `main` | `a8bdcea` | [Main CI #29](https://github.com/24ishan/sentinel-health-agent/actions/runs/50978235220) |

The [CI workflow](../.github/workflows/ci.yml) covers offline checks. The owner’s [controlled run and cleanup](#integrated-backend-demonstration-part-b2) were separate. The merge did not activate application controls or change clinical advice publication.

### Integrated backend demonstration, Part B2

**Implementation.** On base `029dd12`, the test-only host shares the offline security and review schedule with a four-gate scenario using disposable Kafka, PostgreSQL, pgvector and synthetic MCP stdio. The viewer accepts both report modes.

**Independent approval.** ChatGPT inspected the B2 implementation and verified all 11 paths and patch SHA-256 `620c5df5286811918a0866c6c792524dabdb20a4403e2108a2860f6b02a59e2c`. The owner separately authorized controlled execution after isolation preflight.

**Offline verification.** Codex ran the [focused offline checks](integrated-backend-demo.md#focused-offline-verification) with all four gates disabled. **448 unit tests passed in 4.33 seconds** including 14 controlled adapter and reporting checks. After moving tracing suppression into the runner’s async context, 22 focused tests passed in 2.06 seconds and the dedicated integration case skipped before setup in 1.27 seconds. Ruff lint and format checks passed on four Python files. A fresh offline result matched B1 exactly. Six Node viewer checks passed using the approved offline file and in-memory parser cases.

**Controlled execution.** The project owner ran the authorized scenario exactly once. **1 passed in 8.30 seconds.** ChatGPT independently inspected all 21 stages of the [actual report](integrated-backend-demo.md#controlled-result). Codex subsequently validated the same file with the viewer parser without rerunning the scenario.

**Cleanup.** The report recorded successful teardown, including owned container and tmpfs removal and MCP child termination. The owner independently confirmed both Docker ownership-label queries returned no containers.

**Local closure checks.** With all four flags disabled, Codex ran the repository-wide checks in the retained Python 3.11.14 environment. Dependency consistency, Ruff 0.15.4 lint and formatting of 154 files passed. **1,628 unit tests passed in 21.67 seconds** in the host environment. The local run reused installed dependencies.

### Integrated backend demonstration, Part B1

Codex generated a fresh complete offline report identical to the approved Part A example. Five local viewer checks passed, including incomplete prefixes, invalid data and overlapping file reads. A separate headless Chrome smoke check used a temporary instrumented copy to exercise local selection, rendering 19 stages and expanding individual and all stages. No web server or live integrations were involved.

### Integrated backend demonstration, Part A

At base `029dd12`, Codex ran the [focused offline checks](integrated-backend-demo.md#focused-offline-verification) with all integration flags disabled. **259 tests passed in 3.25 seconds**, including eight new demonstration tests. Ruff lint and formatting passed on both Python files. A separate offline execution returned a complete 19-stage report with seven ASGI requests, four coordinated turns, one in-process MCP profile call and three separate alert reads. This establishes no new hosted CI, infrastructure, clinical safety or activation evidence.

### Phase 12 hosted verification

The independently verified GitHub results show that both the **Ruff** and **Unit tests** jobs passed on each run.

| Event | Revision | Successful run |
| --- | --- | --- |
| PR #29 | `63d28f5` | [PR CI #25](https://github.com/24ishan/sentinel-health-agent/actions/runs/50906877175) |
| Push to `main` | `9375fa0` | [Main CI #26](https://github.com/24ishan/sentinel-health-agent/actions/runs/50908102992) |

The [CI workflow](../.github/workflows/ci.yml) covers offline checks. [Controlled PostgreSQL verification](authentication.md#controlled-combined-results) ran separately. The merge did not apply migrations 005 or 006 to the application database or activate the standalone controls.

### Phase 12 consolidated offline regression

**The project owner reported 1,606 tests passed in 12.38 seconds** in the retained Python 3.11.14 environment with PG17, Kafka and MCP stdio disabled. No source changes or service startup were needed. ChatGPT independently rechecked the Phase 12.6B checksum, branch, HEAD, complete 49-path working set, whitespace and empty staged diff. Codex previously verified all 128 recorded package versions, `pip check`, repository-wide Ruff lint and formatting (149 files). These are local results. The closure changes affect documentation and verification instructions only.

Codex’s earlier full run was interrupted after 444 passes in 916.81 seconds. Fresh collection placed the next case in [test_api_lifecycle.py](../tests/unit/test_api_lifecycle.py). In the bounded two-test diagnostic, the preceding test passed and finished teardown. During `test_slow_init_cancelled_and_joined_before_disposal`, asyncio logged two permission errors writing to its internal wakeup socket. The 15-second traceback showed `asyncio.run()` waiting in default executor shutdown. The 90-second limit interrupted pytest after one pass. The owner ran the same pair in the normal PyCharm terminal and both passed in 0.63 seconds before the full run above. The evidence suggests an environment-specific restriction. The exact rule is unconfirmed.

### Earlier verification evidence

Phase 12.6B matched the approved Phase 12.6A patch byte for byte before and after the single authorized execution, before documentation changes. **One scenario passed in 2.17 seconds on disposable PostgreSQL 17.8.** All 13 requests matched, with five agent invocations and four executor calls. The fixture verified cleanup and Docker independently confirmed destruction of the owned container. See [final results and scope limits](authentication.md#controlled-combined-results). All integration flags were disabled afterward.

Phase 12.6A started from the byte-identical reviewed 49-path Phase 12.5C patch. The retained Python 3.11.14 environment matched all 128 recorded versions and passed the offline requirements check and `pip check`. With all three integration flags disabled, Codex ran the [focused offline commands](authentication.md#offline-rehearsal-and-gate). **389 tests passed in 2.61 seconds.** The 13 requests reached the agent five times and the executor four times. Unique selections succeeded. Unsupported and ambiguous selections returned no answer and a fixed test-only HTTP 502. Separate coordinator checks verified no publication attempt, unchanged prior history and lease release for stale-only and ambiguous evidence. The PG17 case skipped before fixture setup in 0.45 seconds. Ruff lint and formatting passed on six files after correcting one line wrap. No live provider, database, browser launch, hosted CI or application activation was involved.

Phase 12.5C started from the byte-identical reviewed 41-path patch with SHA-256 `16288aee4b9935e7fdb44b21f4f79c2d0311e1a721e6c500b88fe09a4fb924df`. The approved extension covers three diagnostic calls in the RAG retry decorator. Codex expanded the initial 16 checks to cover both decorated callers and the legacy timeout path. All 25 focused offline checks passed in 0.83 seconds. Ruff lint and format checks passed on eight Python files. These synthetic checks used mocked dependencies and no application startup or live integration.

Phase 12.5B started from the byte-identical reviewed 38-path patch with SHA-256 `2c5ee7232e2e8e8c3da14b8f76be0db9f5566f6c7436d6da53c6e5655098e5c7`. Codex ran focused review, alert generation, reader and worker checks offline with all integration flags disabled. All 136 tests passed in 1.20 seconds. Ruff lint and format checks passed on the two new Python files. The independent alert display check uses a synthetic response. These results establish no database durability, real reviewer authorization, hosted CI or application activation.

Phase 12.5A started from the independently reviewed 36-path closure patch with SHA-256 `207d907e40ae8af544450a26860f73e0e81b1ccc330226133a348791c5d22939`. The reconstructed baseline matched byte for byte. Codex ran 196 focused audit, orchestration and session tests offline in 1.50 seconds, all passing. Ruff lint and formatting passed on both new Python files. An initial rejection fixture accidentally selected an exact excerpt and was corrected. The session tests use scripted transactions. No live integration or hosted CI result is claimed.

Phase 12.4C started from the independently reviewed 34-path patch with SHA-256 `b55372d2a1ba38bdc3d1effdbda5fe0bfdaf22125dbe939b7477880d2d84b055`. The reconstructed baseline matched byte for byte. Codex ran focused offline orchestration, session, MCP double, authorization, reader and shared security checks with all integration flags disabled. All 302 tests passed in 2.94 seconds. Ruff lint and formatting passed on six files. That rehearsal used free-text compatibility mode. Phase 12.6A subsequently exercised extractive mode offline. No live model, integration or hosted CI result is claimed.

Phase 12.4B started from the byte-identical 34-path Phase 12.4A patch with SHA-256 `26f0630c13da832b147b97db1348955923d4086118a781b10c3317655787c14d`. Codex ran the focused orchestration, session, authorization and shared synthetic security suites offline. All 191 tests passed in 2.15 seconds with integration flags disabled. Ruff lint and formatting passed on four files after correcting one line wrap. No integration, hosted CI or activation result is claimed.

Phase 12.4A started from the independently reviewed demo patch with SHA-256 `08ed9dd7a56a9eafaaa8f2bc29536716683238df6f78a87c3c39aaee8874d766`. All 30 paths matched byte for byte. Focused offline checks passed 251 tests in 3.21 seconds across orchestration, sessions, MCP doubles, authorization, its reader and the shared security rehearsal. Ruff lint and format checks passed on four Python files. No integration or hosted CI result is claimed.

Before demo development, the baseline matched all 27 files of verified patch `329765b23eb52f114a27044cf45b57aaaac59ded165058dd54a6f4c142699924`. The [offline demo checks](authentication.md#local-synthetic-security-demo) passed 102 tests in 1.36 seconds, including six demo checks and the 11-request rehearsal. Ruff lint and format passed on three Python files. This covers the extracted test probe with simulated sessions. The later browser exercise also used simulated sessions. The earlier PostgreSQL result below predates extraction. Phase 12.6B subsequently verified the final shared harness.

Phase 12.3C controlled verification passed one scenario in 2.15 seconds on disposable PostgreSQL 17.8. The 11 requests reached the agent three times and the synthetic executor twice. A forbidden tool was rejected before dispatch. Committed binding and patient grant revocations blocked the next request. Restoring the binding allowed reuse of the same unexpired token. Container and tmpfs cleanup were confirmed. This is local synthetic evidence only.

Phase 12.3C preparation started from the independently verified Phase 12.3B patch `cd04ecb1a4588f8cdedcbabc82b3998948d2cf99fe012b42d2d8e027fbac014b`. All 24 files matched. The [offline checks](authentication.md#combined-security-verification) passed 96 cases in 1.29 seconds, including the 11-request ASGI rehearsal. The gated module skipped its one case in 0.46 seconds with PG17 disabled. Ruff lint and format checks passed on three files. No database, migration, live provider or application activation was involved.

Phase 12.3B controlled verification passed all four cases in 2.16 seconds on disposable PostgreSQL 17.8. The [binding results](authentication.md#controlled-postgresql-results) cover transaction rollback, constraints, revocation, visibility, reactivation, unrelated row preservation and verified container and tmpfs disposal. The earlier offline run remains separate evidence.

Phase 12.3B [offline verification](authentication.md#offline-verification) passed 227 tests in 1.37 seconds (37 new binding and HTTP cases plus 190 authentication and authorization regressions). Ruff lint and formatting passed on eight Python files. All 128 installed distributions matched the fresh dependency resolution and pip check passed. The isolated ASGI app used signed synthetic tokens, the two real reader implementations and simulated SQLAlchemy sessions. These checks provide no evidence of PostgreSQL execution for migration 006, live provider compatibility, deployment or hosted CI.

Phase 12.3A [offline verification](authentication.md#offline-verification) passed 190 tests in 0.99 seconds (87 authentication, 63 authorization and 40 reader cases). Ruff lint and format checks passed on four Python files. A disposable Python 3.11.14 environment resolved the pinned development requirements and passed pip check. No hosted CI or live provider testing is claimed. The incoming Phase 12.2 cumulative patch matched the independently verified SHA-256 `4ad91c7a3094a98ff3dcf2f17bd32599a25c63c8bd6d7bb4c8aa7223135ea985`.

Phase 12.2 controlled verification passed all nine cases in 2.50 seconds on disposable PostgreSQL 17.8. The [reviewed patch and test evidence](authorization.md#controlled-postgresql-results) cover the unchanged implementation, migration rollback, constraints, authorization, revocation, transaction visibility and preservation of unrelated records. Container and tmpfs cleanup were verified. This is local evidence only.

Phase 12.2 [focused offline verification](authorization.md#offline-verification) passed 189 tests in 1.34 seconds (40 reader, 63 authorization, 58 graph and 28 session cases). Ruff lint and formatting passed on seven files. SQLAlchemy compiled the PostgreSQL query and processed synthetic results with session doubles. This does not establish migration validity, real constraint enforcement, concurrent PostgreSQL behavior or hosted CI status.

Phase 12.1 focused local verification on top of `fb17052` passed 149 tests in 1.21 seconds (63 authorization, 58 orchestration and 28 session tests). Ruff lint and formatting checks passed on four Python files. [Offline verification](authorization.md#offline-verification) used injected synthetic facts and test doubles. No hosted checks, live authentication, database or MCP execution are claimed for this change.

Phase 11 hosted CI #23 and #24 covered offline quality gates. The following controlled integration results were verified locally.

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

**Migration 007 was applied and verified on the retained database. Do not
rerun it.** See [Gate 2A evidence](operations-batch1.md#gate-2a-migration-007).
**Migration 008 was applied and verified on the retained database. Do not
rerun it.** The Batch 1 attempt predates these details and must
remain unchanged.

**Migration 003 was exercised only on disposable PostgreSQL 17.8.** After correcting an ORM numeric default discrepancy, all 22 registry integration tests passed in 2.39 seconds. Fresh ORM and migration schemas matched. Checks covered constraints, identity guards, rollback and preservation of three synthetic legacy rows. The fixture verified unique container ownership, tmpfs-only data storage, a random loopback port, generated credentials and cleanup. No application database, legacy corpus or model was accessed. This run does not verify live data or deployment.

E6 ended with 2 patients, 2 histories, 129 legacy alerts, one completed alert, one durable rejection, 473 embeddings and zero queued jobs. The controlled group was empty at offset 4 with zero lag. This records a local exercise only.

E5B on `f7b55ee` plus the local scenario recorded **1 passed in 7.23 seconds**. Real disposable PostgreSQL and Kafka exercised persistence, acknowledgment ordering and restart. In-process API history showed the same alert before and after mocked enrichment. No deployment, live AI or hosted CI verification.

E5A on `9fb0123` plus local simulator and test changes recorded **392 offline unit tests passed, 0 failed, 0 skipped**. No integration run or hosted CI result for E5A.

D4 on `dcaa74b` plus local test and documentation changes recorded **463 passed, 0 failed, 0 skipped** across 332 offline unit, 112 disposable PostgreSQL and 19 disposable Kafka tests. The 20 combined enrichment cases are included in the PostgreSQL total. See [verification evidence and limits](alert-persistence-foundation.md#phase-91d-verification). No live Ollama, application infrastructure or deployment was exercised.

For engineering rules, approvals and session startup, follow [AGENTS.md](../AGENTS.md).
