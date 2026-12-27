# Knowledge registry

[RegistryBase](../app/vector_db/registry_models.py) owns separate PostgreSQL metadata. [Migration 003](../migrations/003_knowledge_registry.sql) defines the same four tables and identity guards in a single transaction. Both require pgvector to be installed already. Neither path runs from `init_db.py`, application startup, upload or retrieval. The migration does not read or alter legacy vectors or alert tables.

## Identity and configuration

- **Document** — supply the same UUID on every retry and replacement. The display name can change. A filename or digest cannot establish logical ownership.
- **Revision** — a document UUID and the SHA-256 of the PDF bytes identify a revision. A second document may use the same content. The first insert records the original PDF basename in `source_name` and a timezone-aware `created_at` defaulting to PostgreSQL `now()`. A trigger rejects revision updates. Retries and renames reuse the existing revision and preserve both fields. The name is provenance only.
- **Index** — a revision and configuration SHA-256 identify an indexing version. An update trigger freezes the index UUID, document and revision IDs, canonical configuration and digest, and expected chunk and page counts. Lifecycle state, attempts, token, lease expiry and captured generation remain available for guarded updates. Composite foreign keys tie the index to its revision's document and the active pointer to an index of that same document.
- **Chunk** — the primary key is the index UUID and zero-based ordinal. Page numbers start at one. The exclusive end offset minus the start offset must equal the content length in characters. Each embedding has 768 dimensions.

Use [IndexConfiguration](../app/vector_db/registry_contracts.py) to produce compact, recursively key-sorted JSON encoded as UTF-8. It includes the preparation version, size and overlap, parser name and version, embedding provider, model name, resolved lowercase SHA-256 digest and dimension. Preserve the exact text for hashing. The database checks its digest, required keys, model digest format and dimension. The typed contract supplies canonical serialization and validates inputs. No model is contacted or authenticated. Equal vector dimensions alone do not establish compatibility.

## Standalone text queries

Choose one of the [standalone query services](../app/vector_db/registry_query.py) explicitly. Both require a dedicated, initialized `OrderedEmbeddingProvider`, the corresponding reader, an expected `EmbeddingIdentity` and an optional finite positive `request_timeout` in seconds (default 60). The caller owns provider initialization and cleanup. Use one instance sequentially and do not share its provider with concurrent requests or ingestion.

- `RegistryQuery(provider, reader, expected)` calls [RegistryRetrieval](#standalone-dense-retrieval) with `search(vector, expected, limit)` and returns `tuple[RetrievedChunk, ...]`.
- `RegistryHybridQuery(provider, reader, expected)` calls [RegistryHybridRetrieval](#standalone-hybrid-retrieval) with `search(query, vector, expected, limit)` and returns `tuple[HybridHit, ...]`. The lexical input is the exact same text supplied for embedding. Neither service selects a model or switches retrieval modes.

Call `await service.search_text(query, limit=5)`. A query must be a nonblank UTF-8 encodable string of at most 4,096 characters without NUL. The limit must be an integer from 1 through 32, excluding booleans. Validation precedes dependency calls.

The raw-text baseline sends the exact supplied text, including whitespace, in one `embed((query,))` call. It adds no prefixes and performs no trimming or truncation. Whether a particular model requires different query and document preprocessing remains unresolved. Matching identities alone cannot demonstrate preprocessing compatibility or retrieval quality.

The provider must report a valid identity matching the expected provider, model name, SHA-256 and dimension before and after embedding. Missing or mismatched identity or an invalid response raises `ProviderError` before retrieval. Both services validate exactly one finite, nonzero 768-dimensional float32 vector and return the reader's tuple unchanged, including a legitimate empty tuple.

One absolute cooperative deadline covers embedding and retrieval. Pending caller cancellation takes precedence over expiry, then the underlying failure, including when a dependency catches cancellation and returns or raises a different error. Both services check for late successes and failures even before the timeout callback runs. Cooperative deadlines cannot forcibly stop remote work or guarantee detection if a dependency explicitly clears pending cancellation. Provider and database failures propagate without retries, fallback or synthesized results. The service performs no caching or answer generation and has no application wiring.

[Offline query tests](../tests/unit/test_registry_query.py) exercise both entry points with synthetic embeddings and mocked readers. Phase 10.4B passed independent ChatGPT review with no blocking defects. The hybrid query service has no end-to-end model or database verification. The [disposable PostgreSQL checks](#disposable-hybrid-verification) exercised the reader directly.

### Controlled preprocessing comparison

Phase 10.3C1 used the [explicit retrieval probe](../tests/integration/registry_retrieval_probe.py) on the local branch based on `52d5be7`. The comparison passed independent review and was committed as `9aec1a0`. The script contains the frozen fictional documents D1–D6, questions Q1–Q6 and sole expected ID Dn for each Qn. Preserve these fixtures for reuse. The script is outside pytest discovery and hosted CI execution. Only run it with explicit authorization and the approved base URL supplied at invocation.

```bash
env -u OLLAMA_API_KEY -u OLLAMA_HOST PYTHON_DOTENV_DISABLED=1 PYTHONPATH=. python -B -u tests/integration/registry_retrieval_probe.py --endpoint '<authorized-base-url>'
```

The adapter initialized with provider `ollama`, model `nomic-embed-text:latest`, dimension 768 and pinned catalog digest `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f`. The pre-call and post-call catalog checks and exact response model checks passed. The digest came from an earlier observation, without independent provenance verification.

Four sequential requests returned six vectors each. Raw documents took 9.847 s, raw questions 4.505 s, documents prefixed with `search_document:` plus one space 0.403 s and questions prefixed with `search_query:` plus one space 0.309 s. All 24 vectors passed the registry float32 validator. Total elapsed time was 15.296 s through client closure. The run disabled environment proxies and redirects, used finite transport timeouts, 60-second cooperative call budgets and a 180-second overall budget. No retries occurred. The probe saves neither vectors nor endpoint.

The probe checked parallel, orthogonal and opposing unit vectors against distances 0, 1 and 2. It ranked all six documents per question by ascending cosine distance using Python double-precision `math.fsum` and `math.hypot`, breaking ties by ascending document ID. Ranks start at one. Mean reciprocal rank (MRR) averages the reciprocal of the expected document's rank.

| Question | Expected | Raw rank | Raw top three | Paired rank | Paired top three |
| --- | --- | ---: | --- | ---: | --- |
| Q1 | D1 | 1 | D1 D2 D5 | 1 | D1 D2 D5 |
| Q2 | D2 | 1 | D2 D1 D5 | 1 | D2 D1 D5 |
| Q3 | D3 | 1 | D3 D4 D6 | 2 | D4 D3 D6 |
| Q4 | D4 | 1 | D4 D3 D5 | 1 | D4 D3 D5 |
| Q5 | D5 | 1 | D5 D6 D1 | 1 | D5 D6 D4 |
| Q6 | D6 | 1 | D6 D5 D3 | 1 | D6 D5 D3 |

Raw text achieved 6/6 top-1 accuracy and 1.000000 MRR. Paired prefixes achieved 5/6 and 0.916667 MRR. For Q3 the paired strategy placed the export instructions ahead of the charging location. These six single-label examples assume positional correspondence and cover one model and one run. Fixed request order and possible warm-up effects preclude a latency comparison. No database search, clinical evaluation or live corpus verification occurred. This observation leaves model-specific preprocessing compatibility unresolved. The raw-text baseline, existing configuration hashes and production behavior are unchanged.

### Controlled end-to-end retrieval

Phase 10.3C2 exercised the [explicit end-to-end probe](../tests/integration/registry_retrieval_e2e_probe.py) once on top of `9aec1a0`. Independent ChatGPT review approved C2 with no blocking defects. Both controlled probes are ready for the combined C1/C2 PR.

The filename excludes the C2 probe from default pytest discovery. Hosted CI does not invoke it. Each execution requires explicit approval for both the disposable PG17 fixture and the endpoint. Supply the approved base URL at runtime only. The unit helper path provides the synthetic PDF writer.

```bash
env -u OLLAMA_API_KEY -u OLLAMA_HOST PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 PYTHONPATH=tests/unit SENTINEL_PROBE_ENDPOINT='<authorized-base-url>' python -B -m pytest -q -s tests/integration/registry_retrieval_e2e_probe.py --tb=short -ra
```

The probe reused C1's frozen documents, questions, sole expected IDs and pinned Ollama identity unchanged. Before embedding, each generated PDF yielded exactly one page and one chunk matching the complete original text at offsets `[0, len(text))`. The ingestion request also pinned the PDF byte digest. Six sequential ingestions used one attempt each through the real adapter, reservation, staging and publication services. A separate initialized adapter instance served six sequential raw-text queries via `RegistryQuery` and `RegistryRetrieval` with SQL limit six.

An HTTP request guard allowed catalog reads and only the next exact single-input embedding payload at the configured destination, with truncation disabled. The guard charged attempts before dispatch and enforced a ceiling of 12. The run made **12 embedding attempts and 26 catalog reads** with no retries, prefixes or fallback. The client rejected credentials and disabled environment proxies and redirects. Transport and service timeouts were finite, with a 300-second cooperative probe budget and separate fixture timeouts.

**One case passed in 4.82 seconds** on disposable PostgreSQL 17.8 with pgvector 0.8.1. Probe time was 2.659 seconds, including 1.947 seconds for ingestion with initialization and 0.631 seconds for queries with initialization and numerical checks. The fixture verified ownership, a random loopback port, generated credentials, explicit database identity and tmpfs-only data storage using the local image with `--pull=never`. The fresh ORM database contained six active `READY` indexes and six chunks. The client closed, temporary PDFs were removed and the fixture verified container and tmpfs cleanup.

| Question | Expected | Rank | SQL order, nearest first | Query seconds |
| --- | --- | ---: | --- | ---: |
| Q1 | D1 | 1 | D1 D2 D5 D6 D3 D4 | 0.087 |
| Q2 | D2 | 1 | D2 D1 D5 D4 D6 D3 | 0.135 |
| Q3 | D3 | 1 | D3 D4 D6 D5 D2 D1 | 0.075 |
| Q4 | D4 | 1 | D4 D3 D5 D6 D1 D2 | 0.125 |
| Q5 | D5 | 1 | D5 D6 D1 D4 D2 D3 | 0.101 |
| Q6 | D6 | 1 | D6 D5 D3 D4 D2 D1 | 0.099 |

Stored configuration, model identity and float32 vectors matched the supplied configuration and captured responses. All 36 hits matched their document, revision, source, digest, index, generation 1, page 1, ordinal 0, offsets and exact content. Snapshots of all four registry tables including row versions were unchanged after the queries.

The independent Python cosine calculation used the same captured float32 vectors and double-precision `math.fsum` and `math.hypot`. Maximum absolute error across 36 SQL distances was `1.33460715812e-7` against tolerance `1e-5`. SQL order agreed with the reference for all pairs. Reference gaps of at most `2e-5` are reported as near-ties because each distance can differ by the tolerance. None occurred. The probe separately checks ascending SQL distances and document UUID order for exact ties.

Top-1 accuracy was 6/6 and MRR was 1.000000. For every question, the first three results matched C1 raw text in order. C1 paired prefixes placed D3 second for Q3 and changed Q5's third result. C2 used individual raw requests and did not repeat the paired comparison. SQL agreement verifies retrieval mechanics for these inputs. The six synthetic examples do not establish semantic or clinical quality, an optimal preprocessing policy, model provenance, general ranking precision or production performance. No application database, migration, existing corpus or live application integration was involved.

## Standalone extractive answers

After [PR #26](https://github.com/24ishan/sentinel-health-agent/pull/26) merged the retrieval benchmark at `f9d993a`, Phase 10.6A added [RegistryAnswer](../app/vector_db/registry_answer.py) as a standalone service. The registry remains inactive. Independent ChatGPT review approved the five-file 10.6A patch without blocking defects. The optional adapter below was added separately.

Construct `RegistryAnswer(search, generate, request_timeout=90)` with a dense [RegistryQuery](#standalone-text-queries)-compatible dependency and an async callable accepting two strings. Call `await service.answer(question, limit=6)`. The usual raw question rules apply. The limit must be an integer from 1 through 6, excluding booleans. The service calls dense search once and assigns request-local IDs E1 through E6 in retrieval order. Empty retrieval returns `Abstention("empty_retrieval")` without invoking the generator.

The selector receives fixed trusted instructions separately from a compact JSON string containing the untrusted question and ordered source IDs and contents. Adapters must preserve that separation. There are no tools or external actions. The serialized data limit is 24 KiB and the raw response limit is 16 KiB, both measured in UTF-8 bytes. Oversize data raises a validation error without truncation. The generator is called at most once and must return JSON text in one of these forms.

```json
{"status":"answer","evidence":[{"source_id":"E1","quote":"exact source text"}]}
```

```json
{"status":"abstain","evidence":[]}
```

- An `ExtractiveAnswer` contains an immutable tuple of one to six citations in selection order. Each nonblank quote must occur exactly once in the specified chunk, including overlapping occurrences. No trimming, normalization or case folding is applied. Multiple distinct excerpts from one source are allowed. Repeated spans on the same document revision and page are rejected even across overlapping chunks.
- Python derives all provenance from the retrieved chunk, including document and revision IDs, display and source names, publication generation, index ID, content and configuration fingerprints, page and ordinal. Citation offsets count Python characters on the prepared page, zero-based and end-exclusive. The start is the chunk start plus the unique match position.
- Explicit abstention returns `Abstention("model_abstention")`. Invalid output raises `EvidenceValidationError` for the entire response. Duplicate JSON keys, unexpected fields, authored answers, supplied metadata, unknown IDs and ambiguous or fabricated excerpts are rejected.
- One finite positive cooperative time budget covers retrieval and generation. A dependency may have a shorter deadline. Pending caller cancellation takes precedence over expiry, including when a dependency returns or translates cancellation. Failures propagate without retries or fallback. Cooperative cancellation cannot force remote work to stop or detect cancellation deliberately cleared by a dependency.

**Exact quotation verifies provenance only.** It cannot establish semantic relevance, completeness, answerability or clinical accuracy. There is no similarity or RRF confidence threshold. [Offline answer tests](../tests/unit/test_registry_answer.py) use synthetic evidence and mocked dependencies. The [controlled answer results](#controlled-answer-results) cover one fixed-context run.

## Ollama evidence selection

The optional [gateway evidence route](model-gateway.md#registry-routes) shares
the same chat and catalog checks. It returns native JSON text to the caller.
Only the existing answer service validates quotation provenance. The evaluation
and direct generator interface remain independent of gateway execution.

Construct [OllamaEvidenceGenerator](../app/vector_db/ollama_evidence_generator.py) with a dedicated, caller-owned `ollama.AsyncClient`. Initialize it explicitly with `await generator.initialize()` and pass it to `RegistryAnswer` for sequential use. The caller must keep the client configuration fixed, use a direct transport with no retries or proxies, disable redirects and environment settings, supply no credentials and close the client. The adapter checks finite positive HTTPX timeouts and client settings through the pinned Ollama 0.6.1 client's internal HTTPX client.

The catalog must contain exactly one `llama3.2:latest` matching `a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72` at initialization and around each chat. The response model must match. An operational failure aborts the evaluation. Catalog checks cannot authenticate model provenance or exclude a temporary change during inference.

Each non-streaming chat uses only the trusted system instructions and one untrusted user JSON message, no tools or history, a JSON schema, temperature 0, seed 42, context size 8192 and at most 512 predicted tokens. The service still validates every selection. A length stop, unexpected assistant message or invalid selection counts as invalid output. A transport, protocol or identity failure is operational. Byte limits do not guarantee token fit or exclude server-side truncation. Structured output and role separation cannot guarantee instruction adherence.

## Evaluation contracts and datasets

The [evaluation contract](../tests/evaluation_contract.py) describes the two
Phase 10 protocols and a [scripted composed protocol](#scripted-composed-evaluation).
Dataset v1 reuses the six documents and
ordered Q1–Q18 cases from the [retrieval benchmark](#frozen-retrieval-benchmark)
and all 21 required phrases from the [answer benchmark](#frozen-answer-evaluation).
Both original manifest checks must pass. Their digests also cover protocol
settings, so neither serves as the shared dataset fingerprint.

| Cases | Answerable | Retrieval expectation | Fixed-context answer target |
| --- | --- | --- | --- |
| Q1–Q15 | Yes | `scored` against labeled chunks | `complete` |
| Q16–Q18 | No | `ranking_only`, excluded from scores | `correct_abstention` |

These are expectations, independent of historical results. Retrieval has no
new success threshold. Each ID must appear once in frozen order with its
original category, chunk labels and required source phrases. Several phrases
can refer to one chunk. The contract checks each fixed E label against source
order, document UUID, D label, ordinal zero, text and content hash, then checks
the required chunks per question. In ranked context, `RegistryAnswer` assigns
E labels by position. The composed evaluator resolves them through
the actual returned chunks before comparing evidence.

Dataset v1 SHA-256 is `3172b610de04d0a78acdf7b444aa4c5e605d3ed11f17a97d83bc65a805ad194b`.
`dataset_fingerprint()` hashes the version, ordered documents and question
texts, fixed source mapping and case fields using the answer benchmark's
canonical JSON encoded as UTF-8. Changed cases need a new reviewed version.

`baseline` accepts `Mode.RETRIEVAL`, `Mode.FIXED` or `Mode.COMPOSED`.
`compatible_with` requires exact equality of mode, dataset version, dataset
digest, scorer digest and execution configuration digest.

- Scorer identity covers a version label and the full frozen rules, including
  the primary categories for retrieval. Bump the scorer version for behavior
  changes even when the written rules stay the same.
- Retrieval configuration covers embedding identity, raw input, truncation,
  paired readers, limit, lexical policy, branch depth and fusion constant.
  Fixed-context configuration covers the generation model digest and exact
  ordered chat payloads, including instructions, inputs, schema and options.
- The composed protocol identifies the paired script version, one-hot query
  encoding, retrieval limit and ranked answer policy. The two sets of scripted
  observations play the roles of reference and candidate under the same protocol.
  Bump the script version for changes to the rehearsal. A relabeled Phase 10
  identity cannot serve as a composed baseline. Identities alone cannot prove
  origin or quality.

Run the [contract tests](../tests/unit/test_evaluation_contract.py) with the
existing offline suites from the repository root. The explicit probes below
remain separately gated.

```sh
env -u OLLAMA_API_KEY -u OLLAMA_HOST -u SENTINEL_PROBE_ENDPOINT PYTHON_DOTENV_DISABLED=1 \
  SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
  SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 SENTINEL_RETRIEVAL_EVALUATION=0 SENTINEL_ANSWER_EVALUATION=0 \
  ../.sentinel-phase12-venv/bin/python -B -m pytest -q -p no:cacheprovider tests/unit/test_evaluation_contract.py \
  tests/unit/test_retrieval_evaluation.py tests/unit/test_retrieval_evaluation_run.py tests/unit/test_answer_evaluation.py --tb=short -ra
../.sentinel-phase12-venv/bin/ruff check tests/evaluation_contract.py tests/unit/test_evaluation_contract.py
../.sentinel-phase12-venv/bin/ruff format --check tests/evaluation_contract.py tests/unit/test_evaluation_contract.py
```

## Local evaluation tracing

The [test-side trace](../tests/evaluation_trace.py) accepts one trusted,
sequential host and one evaluation mode. Only the composed demonstration
uses it directly. A host can observe a
synthetic execution with `with trace.stage("Q1", Stage.GENERATE) as span:`
on a `Trace(Mode.FIXED)`. Only the exact active handle can receive observations.

- A fresh run UUID and frozen question ID identify a case in this run. Every
  stage has its own UUID. The host explicitly attaches a returned
  [TurnAudit](agent-orchestration.md#standalone-turn-audit-metadata) via
  `trace.turn(span, audit)` or a final [gateway Request](model-gateway.md#accounting-boundary)
  via `trace.gateway(span, request)`. Both are optional and retain their own
  distinct IDs. Reusing any UUID within a run fails. The host must verify
  provenance and association. A valid UUID alone proves neither.
- Each case permits `RETRIEVE` for retrieval-only, `GENERATE` for fixed context
  or both in that order for composed evaluation, then at most one `SCORE`.
  In composed mode only, the host marks an empty retrieval on its active
  handle to skip generation. Each execution stage permits one turn and one
  matching embedding or generation request with up to three primary attempts
  and one final fallback. No overlapping stages, duplicates or eviction.
  `trace.records` returns at most 54 immutable records in composed mode
  and 36 in either other mode across the 18 cases.
  `close()` seals an idle trace even if incomplete. Missing stages remain unknown.
- A stage records local monotonic elapsed nanoseconds and how the block
  exited. `RETURNED` means normal control flow. `FAILED`, `TIMEOUT` and
  `CANCELLED` preserve the original exception for the caller without storing it.
  Place an asyncio timeout inside the stage to observe its translated timeout.
  A deadline outside the stage can appear as cancellation. Attach available
  snapshots explicitly before propagation. Never invent a turn for cancellation
  without a returned outcome or infer remote completion.
- An attempt can succeed before a logical request fails. Scoring requires a
  returned execution and, if observed, a successful request. Only a returned
  fixed-context or composed scoring stage may retain an explicit `trace.verdict(span, value)`
  of `Verdict.CORRECT` or `Verdict.INCORRECT`. No correctness is inferred from
  execution, turn status or dispatch. Retrieval has no binary threshold.

The trace keeps turn status and counters, request operation and outcome,
ordered attempt outcomes, fallback flags, tri-state dispatch, token counts
with provenance and separate timings. Unknown values stay unknown. Zero
attempts differ from a missing request. Only disjoint queue and local attempt
times are checked together for containment in request time. Stage, request
and provider durations overlap and must never be added together.

Use only approved synthetic cases. The collector accepts no arbitrary metadata,
prompts, answers, quotes, vectors, tool data, patient identifiers, credentials,
exception text or raw provider responses. IDs and timing may still be linkable.
There is no persistence, logging, network export or protection against a
malicious host. The trace cannot certify execution or replace a durable audit.

Run the [offline trace checks](../tests/unit/test_evaluation_trace.py) from
the repository root with the retained environment.

```sh
env -u OLLAMA_API_KEY -u OLLAMA_HOST -u SENTINEL_PROBE_ENDPOINT PYTHON_DOTENV_DISABLED=1 \
  LANGSMITH_TRACING=false LANGCHAIN_TRACING=false LANGCHAIN_TRACING_V2=false OTEL_SDK_DISABLED=true \
  SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
  SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 SENTINEL_RETRIEVAL_EVALUATION=0 SENTINEL_ANSWER_EVALUATION=0 \
  ../.sentinel-phase12-venv/bin/python -B -m pytest -q -p no:cacheprovider tests/unit/test_evaluation_trace.py \
  tests/unit/test_evaluation_contract.py tests/unit/test_agent_audit.py tests/unit/test_model_gateway.py \
  tests/unit/test_model_gateway_execution.py --tb=short -ra
../.sentinel-phase12-venv/bin/ruff check tests/evaluation_trace.py tests/unit/test_evaluation_trace.py
../.sentinel-phase12-venv/bin/ruff format --check tests/evaluation_trace.py tests/unit/test_evaluation_trace.py
```

## Scripted composed evaluation

Run the [Markdown report](../tests/evaluation_report.py) from the repository
root in a subshell. The command prints results locally. Use
`await tests.evaluation_report.demo()` for the JSON-compatible result of one
paired run and `markdown(result)` to render that same observation.

```sh
(
  unset OLLAMA_API_KEY OLLAMA_HOST SENTINEL_PROBE_ENDPOINT
  export PYTHON_DOTENV_DISABLED=1 LANGSMITH_TRACING=false LANGCHAIN_TRACING=false LANGCHAIN_TRACING_V2=false OTEL_SDK_DISABLED=true
  export SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0
  export SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 SENTINEL_RETRIEVAL_EVALUATION=0 SENTINEL_ANSWER_EVALUATION=0
  ../.sentinel-phase12-venv/bin/python -B -m tests.evaluation_report
)
```

The [runner](../tests/composed_evaluation.py) uses real `RegistryQuery` and
`RegistryAnswer` control flow with scripted dependencies. A one-hot vector
identifies a synthetic question. The reader returns up to three frozen chunks
in scripted order and the selector acts on the actual payload. No live
provider, database, gateway or application participates. Accounting stays
unavailable. Local stage timings cover query and ranking, the scripted
generator callback, and answer scoring separately. They exclude some service
validation and are unsuitable for model latency claims.

For example, Q15 returns D2, D3, D1. The selector cites E1 and E3. Their
document UUIDs and ordinals identify D2 and D1. The runner verifies the
returned chunks against the frozen sources, ignoring only distance, then
translates the positional labels for the existing answer scorer. That scorer
rechecks citation metadata, offsets and quote text. A provenance mismatch
aborts the rehearsal. Only approved labels, counts, metrics and stage
metadata reach the report.

| Measure | Population and interpretation |
| --- | --- |
| Recall@1, Recall@3 and MRR | Macro means over answerable cases with returned rankings. Empty retrieval scores zero. Reciprocal rank stops at the returned list. Primary remains Q7–Q15. |
| Completeness and coverage | Complete answers divided by evaluated answerable cases, and covered phrases divided by their required phrases. Empty retrieval, invalid output and false abstention earn zero coverage. |
| Relevant-source precision | Relevant verified citations divided by all verified citations, including those on unsupported questions. Exact provenance alone cannot establish relevance. |
| Abstention | Correct abstentions and unsupported answers use unsupported cases. False abstentions use answerable cases. Empty retrieval is a separate outcome. |
| Joint success | All relevant chunks retrieved and a complete answer, or explicit correct abstention on an unsupported case. Divide by cases with evaluated outcomes. |

A failed retrieval yields no quality scores. A generation timeout preserves
retrieval metrics. Operational failures are reported separately. A returned
invalid selection receives an incorrect verdict. Cancellation propagates.
Unavailable ratios remain null. Missing required sources indicate retrieval
loss. Missed available phrases or irrelevant sources can also implicate
generation, as in Q14. A false abstention with missing evidence alone does
not establish a generator defect. These labels can overlap and do not prove
root cause.

The comparison checks the composed identity, ordered case set and stage
correlation for both local runs. Both traces must be closed. Every case must
end with a returned score and a verdict matching its expected versus observed
answer status, or with a failed or timed-out execution for an operational
failure. Closing a partial run is valid for inspection only. Cancellation
never qualifies as a completed case. The comparison trusts locally generated
rows and does not validate imported reports. It recomputes deltas on matching rankings
and matching quality outcomes separately. Regressed and improved case IDs
track changes in meeting the expected answer target. Operational losses and
recoveries have separate lists. There are no quality thresholds. The
[recorded example](PROJECT_STATE.md#phase-143-local-verification) demonstrates
the arithmetic on scripted outcomes only.

For [focused offline verification](../tests/unit/test_composed_evaluation.py),
use the same subshell settings above with these commands instead of the report.

```sh
bin=../.sentinel-phase12-venv/bin
$bin/python -B -m pytest -q -p no:cacheprovider tests/unit/test_composed_evaluation.py \
  tests/unit/test_evaluation_contract.py tests/unit/test_evaluation_trace.py \
  tests/unit/test_retrieval_evaluation.py tests/unit/test_retrieval_evaluation_run.py \
  tests/unit/test_answer_evaluation.py tests/unit/test_registry_query.py tests/unit/test_registry_answer.py --tb=short -ra
set -- tests/evaluation_contract.py tests/evaluation_trace.py tests/composed_evaluation.py tests/evaluation_report.py \
  tests/unit/test_evaluation_contract.py tests/unit/test_evaluation_trace.py tests/unit/test_composed_evaluation.py
$bin/ruff check "$@"
$bin/ruff format --check "$@"
```

## Observability compatibility review

**Keep the evaluation local.** The scripted demonstration already exposes
case-level failures, stage timing, evidence checks and matched regressions.
External tools would introduce new disclosure paths without improving the
deterministic scoring of these 18 cases.

Local checks used Python 3.11.14 in the retained development environment.
All 29 direct pins in `requirements.txt` and `requirements-dev.txt` matched
installed metadata and `pip check` found no broken requirements. Relevant
pins include LangChain 1.2.10, Core 1.2.17, Community 0.4.1, LangGraph 1.0.10,
Pydantic 2.12.5 and Ollama 0.6.1. This is one installed resolution, not a
lock on transitive dependencies. No tracer or evaluator was enabled.

| Tool | Compatibility evidence | Additional value and exposure |
| --- | --- | --- |
| LangSmith | Installed transitively at 0.18.0. Core requires at least 0.3.45 and Community at least 0.1.125, both below 1.0.0. Existing synthetic hosts use `tracing_context(enabled=False)`. Enabled callbacks and delivery are untested. | Shared run inspection could help diagnose distributed execution. Tracing can send inputs, outputs, errors and metadata to a configured endpoint. [Hiding inputs and outputs](https://docs.langchain.com/langsmith/conditional-tracing) still leaves other fields. |
| Langfuse | Absent. [Published Python requirements](https://pypi.org/project/langfuse/) admit 3.11. OpenTelemetry API 1.46.2 is installed, but its SDK and OTLP exporter are absent. Dependency resolution and callback compatibility are unverified. | Cross-service timelines may help later. Spans can carry payloads and identifiers to a collector. [Export masking](https://langfuse.com/docs/observability/features/masking) does not protect independent exporters. A private backend still requires access and retention controls. |
| RAGAS | Absent, as are `datasets` and `openai`. [Published metadata](https://pypi.org/project/ragas/) admits 3.11. No resolver, model adapter or metric was exercised. | [Faithfulness](https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/faithfulness/) may add value for free-text answers. Judge calls can expose questions, context and answers to the selected model provider. Usage analytics have a [separate opt-out](https://github.com/vibrantlabsai/ragas). Judge scores require calibration and cannot establish clinical correctness. |

Reconsider only for a concrete gap. First review a specific dependency
resolution in isolation, use synthetic canaries, inspect callbacks and all
outbound paths including errors, retries and shutdown, and define access,
retention and deletion. Prefer the existing allowlisted summaries over raw
framework capture. The review did not verify network isolation or authorize
installation, export or live evaluation.

## Frozen answer evaluation

The [generation-only benchmark](../tests/answer_evaluation.py) reuses the unchanged [retrieval manifest](#frozen-retrieval-benchmark). Its separate SHA-256 is `12d1248bd6ec0ef9df02c9fab7dfae5ddc65dee5d742ca14aee3a3b0c940c7b2`. The fingerprint covers that manifest digest, the generation digest, all ordered chat payloads including instructions, schema and options, required source phrases and scoring rules. Validate before dispatch and preserve this version regardless of results.

Every question receives all six synthetic chunks in D1–D6 order as E1–E6. No database, retrieval ranking or embeddings participate. The fixed context isolates selection, citation validation and abstention behavior. It cannot establish retrieval quality, end-to-end performance, clinical accuracy or generalization.

- The 15 answerable questions have 21 independently specified required source phrases. A phrase counts once when a single verified quote from its labeled source contains it exactly. Report total covered divided by 21. Invalid responses and false abstentions contribute zero covered phrases.
- Recheck each returned citation's metadata and offsets against the synthetic chunk. A mismatch aborts the run. Count verified citations and those from a required source separately. A valid answer is complete only with all phrases covered and no extra sources. Other valid answers on Q1–Q15 are incomplete. A source can be correct while its excerpt misses required evidence.
- Explicit abstention is false on Q1–Q15 and correct on Q16–Q18. Any valid answer on Q16–Q18 is unsupported. Report invalid outputs separately in both groups. Operational failures stop the probe without a final score. Exact phrase scoring is a narrow proxy and can miss semantically sufficient excerpts.

The [explicit probe](../tests/integration/registry_answer_evaluation_probe.py) is excluded from default pytest discovery. The [offline tests](../tests/unit/test_answer_evaluation.py) use synthetic responses only. Each execution requires separate authorization. For an approved run, substitute the approved HTTP base URL with explicit port 11434. The guard pins that destination and the exact request sequence for the run.

```bash
env -u OLLAMA_API_KEY -u OLLAMA_HOST PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_ANSWER_EVALUATION=1 SENTINEL_PROBE_ENDPOINT='<authorized-base-url>' python -B -m pytest -q -s tests/integration/registry_answer_evaluation_probe.py::test_controlled_answers --tb=short -ra
```

The guard charges attempts before dispatch. One initialization GET and a GET/POST/GET sequence per question allow at most 37 catalog GETs and 18 chat POSTs. There are no retries. HTTP connect, write and pool timeouts are 10 seconds each with a 60-second read timeout. Initialization has 60 seconds, each answer has 90 seconds and the probe has a 600-second cooperative deadline. Verify request counts and client closure before accepting the JSON report.

### Controlled answer results

Independent ChatGPT review approved the combined Phase 10.6 implementation without blocking defects. Before execution the reviewed patch was reconstructed against `f9d993a`. Its SHA-256 (`235232e495c024d31a1a139ffa3eb41c37d6593490f29b87904ac990e18ba7cf`), all nine files and the frozen fingerprint matched. The single authorized run passed in 62.24 seconds with the pinned model and digest above, 18 chat POSTs, 37 catalog GETs, zero retries and verified client closure. Probe success means the evaluation completed. No quality threshold was applied.

| Frozen outcome | Questions | Count |
|---|---|---:|
| Complete | Q3, Q5, Q12, Q13, Q15 | 5/15 |
| Incomplete | Q6, Q7, Q9 | 3/15 |
| False abstention | Q1, Q4, Q8, Q10, Q11, Q14 | 6/15 |
| Invalid selection | Q2 | 1/15 |
| Correct abstention | Q16, Q17, Q18 | 3/3 |
| Unsupported answer | None | 0/3 |

Required evidence coverage was 10/21 (47.62%). All 18 accepted citations passed provenance checks. Only 12/18 (66.67%) came from required sources. Q6 quoted “spare batteries” from E6 but omitted the required location. Q7 and Q9 covered their required phrases but also cited five and one unrelated sources respectively. Q2 failed the missing-or-ambiguous quote check and yielded no accepted evidence. No operational failures occurred.

All six documents were always present in the same order. These observations do not evaluate retrieval, clinical safety or general abstention reliability. The benchmark, prompts and implementation remained unchanged after execution.

## Frozen retrieval benchmark

Phase 10.4 merged in [PR #25](https://github.com/24ishan/sentinel-health-agent/pull/25) at `aad62ee` with successful PR CI #17 and main CI #18. Both readers remain standalone. Phase 10.5A adds [test-side evaluation helpers](../tests/retrieval_evaluation.py) and [offline tests](../tests/unit/test_retrieval_evaluation.py). All 45 cases passed in 0.39 seconds using constructed rankings. The [controlled comparison](#controlled-comparison-results) followed in B2. Phase 10.6 later evaluated generation with fixed context. Activation remains pending.

The v1 manifest SHA-256 is `5d61efe607939d4754043bf1984006a75569144b62f2c92a8895c93d20d0f081`. It covers ordered documents, question IDs, categories, exact text, labeled chunk identities, the pinned embedding identity, primary categories and evaluation rules. The fingerprint uses compact sorted-key JSON encoded as UTF-8. Validate it before any later run. Changes require a new reviewed benchmark version. Keep the original [probe](../tests/integration/registry_retrieval_probe.py) documents D1–D6 and Q1–Q6 unchanged.

| Questions | Group | Relevant documents in question order |
|---|---|---|
| Q1–Q6 | Historical regression | D1, D2, D3, D4, D5, D6 |
| Q7–Q9 | Exact terminology | D4, D5, D3 |
| Q10–Q12 | Paraphrases | D1, D2, D6 |
| Q13–Q15 | Mixed terminology | D3, D5 + D6, D1 + D2 |
| Q16–Q18 | No supporting evidence | None |

**Primary comparison** uses macro Recall@3 over Q7–Q15. For each question, divide the number of relevant chunks in the first three by the total number labeled relevant, then average equally across questions. Compute Recall@1 the same way. For Q14 or Q15, one relevant first hit earns 0.5 Recall@1 and a top-1 hit of 1. Reciprocal rank uses the first relevant position, with zero for no match within the cutoff. Report MRR@3 and full-list MRR. Preserve reader order and compare unrounded values.

`compare(dense, hybrid, lexical_ranks)` accepts three mappings keyed by all 18 question IDs. The first two contain ordered sequences of six distinct `(document_label, 0)` pairs. The third contains six optional lexical ranks aligned with hybrid order. Reconstruct the diagnostic lexical list only from complete hybrid results with unique, contiguous non-null ranks starting at one. All-null ranks yield an empty list. This works because all six chunks fit within both branch depths and the result limit. Do not extrapolate it to truncated lists.

The report includes individual scores, per-category means, historical and primary summaries, all 15 answerable questions together and hybrid improvements, regressions and ties versus dense per metric. Q16–Q18 retain separate rankings with no scores or paired counts. Returning a chunk cannot establish answerability or answer correctness. No threshold or abstention policy is applied.

### Later controlled comparison

Independent ChatGPT review of Phase 10.5A verified the patch, all four file hashes and the reconstructed benchmark fingerprint. Phase 10.5B1 prepared the [explicit evaluation probe](../tests/integration/registry_retrieval_evaluation_probe.py) and [request guard and paired reader loop](../tests/retrieval_evaluation_run.py). The [guard tests](../tests/unit/test_retrieval_evaluation_run.py) and scoring tests passed 85 offline cases in 0.55 seconds. Independent ChatGPT code review approved B1 before execution.

The filename excludes the probe from default discovery. Both opt-ins are required before disposable fixture startup. After separate approval for the fixture and a specific endpoint, run from the repository root with the authorized HTTP base URL on port 11434 substituted below.

```bash
env -u OLLAMA_API_KEY -u OLLAMA_HOST PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 SENTINEL_RETRIEVAL_EVALUATION=1 PYTHONPATH=tests/unit SENTINEL_PROBE_ENDPOINT='<authorized-base-url>' python -B -m pytest -q -s tests/integration/registry_retrieval_evaluation_probe.py::test_controlled_evaluation --tb=short -ra
```

Separate authorization is required. Use the isolated PostgreSQL fixture and guarded Ollama request pattern from the [controlled retrieval probe](../tests/integration/registry_retrieval_e2e_probe.py). Verify six exact single-chunk synthetic PDF extractions and use one fixed publication per document with Dn mapped to `UUID(int=n)`. Pin the same model name, digest, provider, dimension and preparation settings. Embed each raw question once without prefixes, rewriting or truncation. Pass the same validated vector and identity to both readers with limit six and the original text to hybrid. Keep reader settings fixed and verify unchanged registry snapshots and citations.

The guard charges each permitted request before dispatch and enforces the ordered sequence of 24 embedding POSTs and 50 catalog GETs. Each of two adapter initializations uses one GET. Every single-input POST has a before and after catalog check. No retries, redirects, environment proxies, credentials, prefixes or truncation are allowed. The HTTP read timeout is 60 seconds with 10 seconds each for connect, write and pool. Initialization, each document and each paired query have 60-second cooperative budgets within a 300-second probe budget. Fixture setup and teardown have separate bounds.

The probe schedules 18 dense and 18 hybrid reads, with no separate lexical calls. It checks dense citations and distances against the verified publications and independent cosine calculations. Each hybrid chunk must match the dense hit at its reported dense rank. The probe checks fusion scores and ordering, registry snapshots including row versions, client closure and PDF cleanup. The existing fixture verifies container ownership and cleanup. Only accept a run after successful teardown.

The JSON report includes the manifest fingerprint, call counts for both readers, complete rankings, individual and grouped metrics, paired counts and separate unsupported-query rankings. Each hybrid entry records both branch ranks, cosine distance and RRF score separately. None is answer confidence. This small fictional corpus cannot establish clinical relevance, model preprocessing compatibility, performance or deployment readiness.

### Controlled comparison results

Independent ChatGPT review approved Phase 10.5B2 with no blocking defects. The reviewed cumulative patch (SHA-256 `0f5069cd604a6da145922979ed625ca6d76ea9dbd022d005e1f3fc3278fd4a2c`, before this documentation update) reconstructed all seven files byte-for-byte against `aad62ee`. All five Python files matched B1. The extracted JSON matched the retained execution log, and independent metric and RRF calculations passed.

Phase 10.5B2 used the reviewed B1 patch on `aad62ee` and the frozen v1 manifest above. The initial run failed in 2.42 seconds when the first catalog GET could not connect. No embedding or reader calls occurred. The fixture verified cleanup. After connectivity was restored, one separately authorized rerun passed in 13.17 seconds without retries.

The rerun verified PostgreSQL 17.8, pgvector 0.8.1 and the pinned 768-dimensional `nomic-embed-text:latest` identity (digest `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f`). It used 24 embedding POSTs, 50 catalog GETs, 18 dense and 18 hybrid searches and no extra lexical searches. All six single-chunk PDF extractions, active READY publications, citations, vectors, RRF checks and unchanged registry snapshots passed. One D3/D2 near-tie had a reference distance gap of approximately 0.00001690245. The client closed, temporary PDFs were removed and the fixture verified ownership, random loopback binding, tmpfs-only storage and cleanup.

| Group | Dense and hybrid Recall@3 | Dense and hybrid Recall@1 | Lexical Recall@3 |
|---|---:|---:|---:|
| Primary Q7–Q15 | 1 | 8/9 | 1/3 |
| Historical Q1–Q6 | 1 | 1 | 0 |
| Exact Q7–Q9 | 1 | 1 | 1 |
| Paraphrase Q10–Q12 | 1 | 1 | 0 |
| Mixed Q13–Q15 | 1 | 2/3 | 0 |
| All answerable | 1 | 14/15 | 1/5 |

Dense and hybrid had identical complete rankings on all 18 questions. Both scored 1 on hit@1, MRR@3 and full MRR in every scored group. All five metrics tied on every answerable question. Q14 and Q15 each retrieved both relevant chunks first and second. The only lexical matches were D4 for Q7, D5 for Q8 and D3 for Q9, each already first in dense order. All lexical metrics therefore equal the lexical Recall@3 column.

Q16–Q18 had no supporting evidence or lexical hits. Both readers still returned six chunks each, led by D3, D5 and D4 respectively. These questions were excluded from scoring. The benchmark shows no ranking change on these inputs and cannot establish general superiority, answer correctness, safe abstention or clinical accuracy.

## Standalone dense retrieval

Construct [RegistryRetrieval](../app/vector_db/registry_retrieval.py) with an async session factory. Call `await reader.search(query_vector, identity, limit=5)`. Before opening a session, the reader checks a strict integer limit of 1–32, a valid `EmbeddingIdentity` and a 768-coordinate vector using the staging validator. Coordinates must remain finite in float32 and the converted vector must be nonzero.

One parameterized SELECT follows each document's active pointer to a same-document `READY` index, its owned revision and its chunks. Retained inactive versions are excluded. The statement observes one publication snapshot. A later publication can change the active pointer.

Eligibility requires exact JSONB equality for provider, tagged or otherwise explicitly supplied model name, lowercase SHA-256 digest and numeric dimension 768. Both [migration 003](../migrations/003_knowledge_registry.sql) and the [ORM schema](../app/vector_db/registry_models.py) require non-null configuration text. Their `ck_indexes_dimension` constraint evaluates `configuration::jsonb` on writes, so invalid JSON cannot be stored. Decoding requires no predicate ordering assumption. Missing keys, JSON nulls and wrong scalar types cannot match the validated values. The reader never parses dimension text as an integer. Different preparation settings remain eligible because the full configuration fingerprint is provenance only.

The reader computes `l2_normalize(embedding) <=> l2_normalize(CAST(:query_vector AS vector(768)))` in the SELECT. The bound vector has an explicit SQL type to select the vector overload. Normalizing both operands temporarily before cosine accumulation addresses the [observed magnitude failures](#disposable-retrieval-verification). The stored coordinates and input validation are unchanged.

Deployment requires the target database to provide the `l2_normalize(vector)` function. Its availability was verified only on pgvector 0.8.1 in disposable PostgreSQL 17.8. Availability on the application database remains unverified.

The reader orders eligible chunks by cosine distance ascending, then document UUID, index UUID and chunk ordinal, with the limit applied in SQL. The reader returns a tuple of immutable `RetrievedChunk` values with raw distance, document ID, display name, publication generation, revision ID, content digest, original source name, index ID, configuration digest, ordinal, page number, offsets and text. No matches produce an empty tuple. Errors and cancellation propagate without retries or legacy fallback.

The caller asserts the query vector's embedding identity. The reader cannot establish vector provenance or clinical relevance. Smaller distance indicates closer vectors. Distance is not confidence. There is no relevance threshold, model call or application integration.

## Standalone hybrid retrieval

Construct [RegistryHybridRetrieval](../app/vector_db/registry_hybrid.py) with an async session factory and call `await reader.search(query, query_vector, identity, limit=5)`. The caller supplies the original query and asserts that the vector represents it under the supplied identity. Before opening a session the reader applies the [text query](#standalone-text-queries) validation rules, the strict integer limit of 1–32 and the [dense reader](#standalone-dense-retrieval) identity and vector checks. It calls no provider.

One parameterized SELECT gives both branches a single publication snapshot. The shared eligible rows use the dense reader's active READY pointer, ownership joins, exact JSONB identity predicates, citation fields and cosine distance with both operands normalized. Each branch selects up to 32 chunks using one-based positional ranks. Ties in each branch and in the final result use ascending document UUID, index UUID and ordinal.

- Dense candidates sort by increasing cosine distance.
- Lexical candidates require `to_tsvector` of chunk content to match (`@@`) the bound raw text parsed by `plainto_tsquery`. Both use fixed `pg_catalog.simple`. Candidates sort by decreasing `ts_rank_cd`. Plain queries require all surviving terms. Common English words can survive, and punctuation can split identifiers. No tokens or no matches leave this branch empty.

A full outer join pairs candidates by `(index_id, ordinal)`. Each present rank contributes `1.0 / (60 + rank)` to reciprocal rank fusion. Missing ranks contribute zero. The reader returns up to the requested limit in descending score order. An empty lexical branch preserves dense order. No eligible chunks yield `()`. There is no relevance threshold, retry or fallback. Errors and cancellation propagate.

Each immutable `HybridHit` contains a `chunk` with the complete `RetrievedChunk` citation and exact cosine distance, even for lexical-only candidates. Separate fields expose `fusion_score`, `dense_rank` and `lexical_rank`. A rank is `None` when absent from that branch's top 32. The score describes rank agreement and position, without any confidence interpretation.

[Offline tests](../tests/unit/test_registry_hybrid.py) compile PostgreSQL SQL and mock execution. The [disposable hybrid verification](#disposable-hybrid-verification) covers PostgreSQL execution on synthetic data. The candidate bounds limit fusion to 64 distinct chunks but do not bound scanning or sorting costs. No new index or migration is required. The [hybrid query service](#standalone-text-queries) is standalone. Application activation remains pending.

## Sequential ingestion

[RegistryIngestion](../app/vector_db/registry_ingestion.py) takes the reservation, staging and publication services plus an ordered embedding provider. Use the same registry database and lease policy across services. Offline coordinator tests use synthetic providers and mocked Ollama responses. The coordinator has no live upload integration.

1. Supply an `IngestionRequest` with a stable document UUID, `PdfSource` and `IndexConfiguration`. Use `ingest_one` or `ingest_batch`. A batch accepts at most 16 distinct document IDs and checks the entire request list before opening files. It processes one document at a time in order. Each publication commits independently.
2. The coordinator checks the configured parser against `pypdf` and its imported version. It prepares one byte snapshot on a worker thread. Keep the original file available. For an explicit retry, supply `retry=True`, the same configuration and the original `expected_content_sha256`. A missing file or changed digest stops that input before reservation. Submit intentional replacements as new revisions with the same document ID.
3. The provider exposes its resolved identity locally without I/O. Provider, model name, SHA-256 and dimension must match before reservation, around each embedding call and before publication. This checks reported metadata only. The provider must preserve input order and bind the reported identity to its output. Neither property can be proved by counting vectors.
4. Only `ACQUIRED` proceeds to staging. Before each embedding attempt, the coordinator renews the lease. It calls the provider outside registry transactions with up to 32 texts, checks exact response cardinality and validates float32 vectors. After the last batch it renews again and calls `RegistryPublication.publish` for the final manifest check and atomic switch.

Each outcome identifies the document and reports a preparation, reservation, ingestion or publication status. It includes the snapshot hash, index ID and generation when available. Non-acquiring reservations skip embedding, including completed inactive versions. Expected provider failures use the current lease to mark failure when possible. A staging or publication rejection stops that input. Later batch items can proceed.

The default call timeout is 60 seconds. The default per-document budget is 900 seconds. Both are cooperative. After each embedding call, the coordinator checks for pending cancellation and expired deadlines before accepting a result, classifying a provider error or retrying. This applies even when the provider catches cancellation and raises `ProviderError`, `TransientProviderError` or `TimeoutError`.

Caller cancellation and document expiry stop intake with `CancelledError` and `TimeoutError`, respectively, without marking the attempt failed. If only the call deadline expires or the provider raises `TimeoutError` within budget, the coordinator reports `PROVIDER_TIMEOUT` when the failure write succeeds. Only an in-budget `TransientProviderError` permits a second call for the same batch. The configurable limit is one or two total calls.

Unexpected errors and uncertain database outcomes propagate and stop further intake. Cancellation cannot forcibly stop synchronous PDF parsing in a thread or guarantee that a database commit was interrupted.

After an uncertain commit, resubmit the same identity, bytes and configuration with `retry=False` and the original expected digest. Inspect the durable reservation result before requesting a new attempt. No failure write compensates for an ambiguous publication. Earlier completed files remain committed.

## Ollama embedding adapter

The optional [gateway embedding route](model-gateway.md#registry-routes) uses
the initialized adapter's existing catalog and inference operations and checks
vector validity before returning the original ordered results. Its model label
allowlist is narrower than the direct adapter's tagged-name contract. Existing
ingestion, retrieval and probes do not use gateway admission or retries.

Construct [OllamaEmbeddingProvider](../app/vector_db/ollama_embedding_provider.py) with a caller-owned `ollama.AsyncClient` configured for an explicit endpoint and an immutable `EmbeddingIdentity`. Use one adapter per sequential caller. Keep the client configuration fixed. All four HTTPX timeouts (connect, read, write and pool) must be finite and positive. The pinned Ollama 0.6.1 client defaults to unbounded timeouts and has no public timeout accessor. The adapter checks `client._client.timeout` and fails closed if that interface is unavailable.

1. Set provider to `ollama`, dimension to 768 and model name to an exact, case-sensitive tagged name such as `local/encoder:v1`. Supply a trusted 64-character lowercase hexadecimal SHA-256 digest. No tag inference, digest prefixes or model downloads are supported.
2. Await `initialize()` before handing the adapter to the coordinator. The catalog must contain well-formed tagged names and digests and exactly one match for the requested name. The digest must equal the expected value. The synchronous `identity` property reads only the verified local state. Initialization does not probe vector dimensions.
3. For each tuple of 1–32 nonblank texts, the adapter checks the catalog, calls `embed` once with `truncate=False`, requires the exact response model and rechecks the catalog before returning vectors. It requires one vector per input and preserves the returned sequence. The coordinator validates dimension, finiteness and nonzero float32 values before storage.
4. A catalog transport, JSON decoding or schema validation failure rejects the current batch but may leave the previously verified identity cached. The next attempt still requires a fresh catalog check. A failed post-check discards the entire embedding response.
5. Once the catalog is decoded, missing, malformed, ambiguous or changed model identity invalidates the adapter. A missing or mismatched model name in the embedding response also invalidates it. Explicitly initialize the adapter again against the original expectation before reuse. A deliberate model change requires a new expected identity and matching index configuration.

The adapter propagates cancellation and performs no retries. HTTPX timeouts become `TimeoutError`. Connection failures surfaced as `ConnectionError`, HTTPX network and remote protocol errors, and Ollama status codes 429, 502, 503 and 504 become `TransientProviderError`. Other Ollama response errors, JSON decoding errors and schema validation failures become terminal `ProviderError`. Unexpected exceptions propagate. The coordinator's call budget includes both catalog reads. Initialization occurs separately.

**Evidence limits.** The embedding response reports a name without a digest. Before-and-after checks cannot guarantee immutable execution provenance or exclude temporary model replacement during inference. A matching count does not prove server ordering. The controlled check below covers ordering and vector validation for three inputs only. Digest semantics, retrieval compatibility, truncation behavior and server-side cancellation remain unverified. No application path uses this adapter.

### Controlled Ollama verification

Phase 10.2E3B at `7d55ea8` exercised the adapter directly against the authorized Windows Ollama server. The initial catalog contained one matching entry, `nomic-embed-text:latest`, with observed digest `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f`. This server-reported value supplied the expected digest for the run. It has no independent provenance verification.

The adapter initialized with provider `ollama` and dimension 768. The exact tagged name and digest matched across 10 catalog reads (discovery, initialization and two per embedding request). All four embedding responses reported the exact model name. The explicit async client disabled environment proxies and redirects and used 10-second connect, write and pool timeouts and a 60-second read timeout.

The run took **12.386 seconds** including discovery, initialization, validation and comparison. The batch returned three vectors in 10.827 seconds. The individual calls returned one vector each in 1.325, 0.045 and 0.045 seconds, respectively. Call timings include catalog checks and vector validation. All six vectors contained 768 finite coordinates and passed the registry's nonzero float32 validation.

1. A sailboat crossed the quiet bay.
2. Fresh bread cooled on a kitchen rack.
3. The telescope tracked a distant comet.

Cosine similarities between returned batch positions and individual requests, rounded to nine decimal places:

| Batch position | Individual 1 | Individual 2 | Individual 3 |
| --- | ---: | ---: | ---: |
| 1 | 1.000000000 | 0.429104842 | 0.497534788 |
| 2 | 0.429104842 | 1.000000000 | 0.379313968 |
| 3 | 0.497534788 | 0.379313968 | 1.000000000 |

Each unrounded diagonal score met the 0.999 minimum and strictly exceeded every nonmatching score in its row and column. The third score exceeded 1 by floating-point roundoff (1.0000000000000002). Positional ordering held for this batch. This observation cannot establish a universal API guarantee.

The run excluded model replacement, digest addressing, oversized inputs and cancellation. It used no database, existing embeddings, real documents or application integration.

## Reservations and retries

Construct [RegistryReservations](../app/vector_db/registry_reservations.py) with an async SQLAlchemy session factory using PostgreSQL READ COMMITTED. All callers should use the same policy. The defaults are `lease_seconds=300` and `max_attempts=3`, including the first grant. Both settings require positive 32-bit integers. The database stores attempts and lease expiry. The budget belongs to the service.

`await service.reserve(document_id, prepared, config)` validates preparation settings, manifest counts and chunk positions before opening a transaction. The caller supplies trusted preparation output and parser/model identities. The service does not reread PDF bytes or authenticate these identities. It seeds the display name from the original basename, locks the document before the index and uses conflict-safe inserts with separate lookups. It captures the current generation only on initial insertion.

| Reservation status | Effect |
| --- | --- |
| `ACQUIRED` | Only this result carries a lease with a fresh UUID token, index ID, attempt, captured generation and database expiry. |
| `IN_PROGRESS` | An unexpired owner retains the attempt, even on explicit retry. |
| `ALREADY_ACTIVE`, `COMPLETED_INACTIVE` | The index is ready. The active pointer stays unchanged. |
| `RETRY_REQUIRED` | A failed or expired attempt has budget left. Only `retry=True` grants another attempt. |
| `EXHAUSTED` | No further attempts under the configured budget. |
| `CONFLICT` | Canonical configuration or counts disagree, an unfinished index is active, or its captured generation is stale. |

Database errors propagate. If commit acknowledgment is uncertain, replay the original identity and inputs with the default `retry=False`. A committed live lease stays unavailable to the replayer until expiry. No token is recovered. Retrying never refreshes the captured generation or deletes staged chunks. Only beginning staging for the new attempt resets its earlier chunks.

`await service.mark_failed(lease)` locks the index and then checks PostgreSQL wall time, attempt, status and token in the update. Success clears ownership and returns true. Lost or expired ownership returns false. Neither operation writes chunks or changes the active pointer.

## Chunk staging and lease renewal

After an `ACQUIRED` result, construct `StagingTarget(document_id, result.revision_id, result.lease, prepared, config)`. Use [RegistryStaging](../app/vector_db/registry_staging.py) with the same session factory and lease policy as reservations. Each operation locks the document before the index, rejects active indexes and stale generations, then checks the token, attempt and PostgreSQL clock after locking. The revision digest, canonical configuration, fingerprint and expected counts must agree. A final ownership check inside the transaction catches expiry during chunk operations.

| Async operation | Contract |
| --- | --- |
| `begin(target)` | For a valid `RESERVED` attempt, delete only this index's earlier chunks and transition to `STAGING` atomically. Repeating it in `STAGING` preserves work. |
| `store_batch(target, items)` | In `STAGING`, accept 1–32 pairs of prepared chunk and supplied embedding. Require 768 finite coordinates and a nonzero vector after float32 conversion. Return the number of new ordinals. Exact replays insert nothing. Content, provenance or vector conflicts abort the whole batch. |
| `verify_complete(target)` | In `STAGING`, compare the ordered rows against every expected ordinal, page, offset and text value. Missing, extra, incorrect or zero-vector rows return false. Success leaves the index in `STAGING`. |
| `renew(target)` | Return an updated lease for the same live reserved or staging attempt. Use the later of the current expiry and database time plus the configured duration (default 300 seconds). Renewal is explicit. |

Invalid inputs raise validation errors. `ChunkConflict` signals conflicting data and `StagingRejected` signals a rejected registry identity, owner or state. Database failures propagate. The service trusts the supplied preparation output and vector origin. It cannot reconstruct the PDF from a digest or verify that a model produced the embeddings. Completeness applies to the supplied manifest at check time.

## Atomic publication and explicit activation

Construct [RegistryPublication](../app/vector_db/registry_publication.py) with the same session factory. Both operations lock the document before the target index and hold shared locks on its chunks through transaction end. Each pointer change increments the generation once. Previously active indexes remain `READY` with their chunks and embeddings intact.

- **First publication.** `await publisher.publish(target)` takes the staging target. It checks the revision, configuration, attempt, captured generation and live `STAGING` ownership. It repeats the exact manifest comparison from `verify_complete` inside this transaction. After any chunk lock wait it checks lease freshness again. Marking the index `READY`, clearing the lease and switching the pointer and generation commit together. Success returns `PUBLISHED` and the new generation.
- **Activation or rollback.** `await publisher.activate(document_id, index_id, expected_generation)` requires a same-document `READY` index. It checks row count, contiguous ordinals, page bounds, offsets, nonblank content and nonzero vectors. Without a supplied manifest it cannot detect every change to text or provenance. A pointer change requires the exact current generation and returns `ACTIVATED`. Switching away and back advances the generation twice, so stale writers cannot rely on the pointer alone.
- **Recovery.** After uncertain commit, replay the same request with its original inputs. Only a live staging owner can publish. For a matching completed attempt, publication replay checks identity and the exact manifest and returns the current generation with `ALREADY_ACTIVE` or `READY_INACTIVE`. It never reactivates an index. Cleared tokens cannot prove which caller committed. Activation of the current pointer returns `ALREADY_ACTIVE` without writing for the current generation or the immediately preceding one. Other stale requests are rejected. Never silently substitute a newer generation.

Registry validation failures raise `PublicationRejected`. Database errors propagate. Failures before commit roll back both writes. Live retrieval still uses legacy storage.

## Database safeguards

Attempts start at one. `RESERVED` and `STAGING` require both an ownership token and a lease expiry. `READY` and `FAILED` require both fields to be null. These constraints describe row shape. They do not enforce transition order, lease freshness or completeness.

A new document starts at generation zero without an active index. A guard rejects document ID changes, generation decreases, jumps larger than one and active pointer changes without an increment. The service enforces readiness and compares the expected generation. Direct SQL writers could bypass these service checks.

## Verification

The [query tests](../tests/unit/test_registry_query.py) use a synthetic provider and mocked reader. Run `PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 python -m pytest -q tests/unit/test_registry_query.py --tb=short -ra` for input, forwarding, identity, response, deadline and cancellation checks.

The [offline reader tests](../tests/unit/test_registry_retrieval.py) compile the actual SELECT with the PostgreSQL dialect and use synthetic rows and mocked sessions. Run `PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 python -m pytest -q tests/unit/test_registry_retrieval.py --tb=short -ra`.

### Disposable hybrid verification

Independent ChatGPT review of Phase 10.4A1 matched the cumulative patch checksum and seven file hashes and reported no blocking defects. Phase 10.4A2 added the [hybrid suite](../tests/integration/test_registry_hybrid_postgres.py) using the existing [dense retrieval fixtures](../tests/integration/test_registry_retrieval_postgres.py). Run only with separate authorization for disposable PostgreSQL.

```bash
PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 python -m pytest -q -s tests/integration/test_registry_hybrid_postgres.py tests/integration/test_registry_retrieval_postgres.py --tb=short -ra
```

The first database run passed 18 cases and failed two in 8.62 seconds. The new eligibility and replacement tests incorrectly expected the replacement filename as the document display name. Reservations seed that name on initial insertion. The corrected tests independently assert the original display name and the replacement revision's source name. Production code and fixtures stayed unchanged.

The rerun passed **20 cases in 8.71 seconds** (7 hybrid, 13 dense) on PostgreSQL 17.8 with pgvector 0.8.1. Each module used its own verified local container with `--pull=never`, generated credentials, a random loopback port and tmpfs-only storage. Each case used a fresh identity-checked ORM database. Both containers and their tmpfs storage passed cleanup checks.

- For `ecg!`, dense and lexical ranks (3, 1) scored 0.032266458495966696, ahead of (2, 2) at 0.03225806451612903. The tests check scores against independent ranks within absolute error `1e-14`. Only the chunk containing both terms matched `ECG, rate` lexically. The common word `the` matched two chunks.
- A 64-chunk corpus exercised disjoint and overlapping top-32 lists, tied scores, duplicate text across documents and limits 1, 5, 31 and 32. Lexical-only hits retained distance 2 and no dense rank. Absent terms and punctuation alone preserved dense order. An empty registry returned an empty tuple.
- Inactive, staging and incompatible populations of 32 each could not displace the eligible replacement. Query scales `1e-30` and `1e30` with mixed stored magnitudes gave distances 2, 0 and 1 in fused ordinal order 0, 2, 1.
- A separate reader saw all three old chunks while publication awaited commit and all three replacements afterward. Both rank sequences and citations matched each generation. These were separate reads before and after commit. No commit was triggered during an in-flight SELECT. Retrieval left all four registry tables and a synthetic legacy table unchanged, including `xmin`.

Independent ChatGPT review of Phase 10.4A2 matched the cumulative patch checksum and all eight file hashes and found no blocking defects. These checks establish behavior for the tested synthetic cases only. They used no migration, application database, existing corpus or model. Real-world retrieval quality, performance and deployment compatibility remain unverified.

### Disposable retrieval verification

The [retrieval suite](../tests/integration/test_registry_retrieval_postgres.py) requires separate authorization. Run only with the local PG17 fixture:

```bash
PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 python -m pytest -q -s tests/integration/test_registry_retrieval_postgres.py --tb=short -ra
```

The Phase 10.3A2 run against `86fa1f1` recorded **7 passed, 4 failed in 4.55 seconds** on PostgreSQL 17.8 and pgvector 0.8.1. Each case used a fresh database and ORM schema in the same verified, uniquely owned container. The fixture used the local image with `--pull=never`, generated credentials, a random loopback port, verified database identity, bounded waits and tmpfs-only data storage. Container and tmpfs cleanup passed.

The passing cases covered empty results, active pointers to non-ready states, exclusion of inactive ready versions, typed JSONB identity comparisons, closer incompatible candidates excluded before the limit, different preparation settings, duplicate synthetic PDFs under distinct document IDs, provenance and deterministic document/ordinal ties. Only one index can be active per document, so an independent index-ID tie cannot arise here. A closer synthetic legacy row was excluded. Registry and sentinel snapshots including row versions were unchanged.

Real reservation, staging and publication services exercised first publication, failed and successful replacements and explicit historical activation. A bounded event barrier paused a replacement after its writes and before commit. A distinct backend read all three old chunks at generation 1 before the writer was released. A new search after commit read all three replacement chunks at generation 2. The test did not overlap commit with an in-flight SELECT.

The cosine probes used ordinal 2 for the parallel vector, 1 for the orthogonal vector and 0 for the opposing vector. The expected ordered distances were 0, 1 and 2 within absolute tolerance `1e-6`. All inputs were finite, nonzero and representable in float32.

| Query scale | Stored scale | Returned ordinals | Returned distances | Result |
| --- | --- | --- | --- | --- |
| 1 | 1 | 2, 1, 0 | 0, 1, 2 | Pass |
| 1e-30 | 1 | 2, 0, 1 | 0, 2, NaN | Fail |
| 1 | 1e-30 | 2, 0, 1 | 0, 2, NaN | Fail |
| 1e30 | 1 | 0, 1, 2 | 1, 1, 1 | Fail |
| 1 | 1e30 | 0, 1, 2 | 1, 1, 1 | Fail |

The original failures affected SQL ordering before the limit. A finite-result check alone would miss the large-magnitude failure. The original run made no changes to stored vectors or production behavior.

#### Read-time normalization results

The local correction against `86fa1f1` passed **13 disposable tests in 4.91 seconds** on PostgreSQL 17.8 with pgvector 0.8.1. The fixture verified a separate owned container, loopback binding, tmpfs storage and cleanup, with one fresh ORM database per case. The original 11 cases retained their assertions. All five axis probes returned ordinals 2, 1, 0 with distances 0, 1, 2.

Two additional 768-coordinate dense cases compared returned distances with an independent Python double-precision calculation using `math.fsum` for the dot product and `math.hypot` for the norms. The mixed query alternated scales of `1e30` and `1e-30`. The three candidates used large, ordinary and small scales. The absolute tolerance of `1e-5` allows for float32 conversion, normalization and accumulation over 768 terms while remaining well below the observed score gaps.

| Dense inputs | Reference distances in rank order | Returned distances | Maximum absolute error |
| --- | --- | --- | --- |
| Ordinary | 0.101858744, 0.989499319, 1.709058460 | 0.101858568, 0.989499321, 1.709058523 | 1.75e-7 |
| Mixed extremes | 0.367725063, 0.998420650, 1.505312949 | 0.367725190, 0.998420647, 1.505312859 | 1.28e-7 |

Both dense cases ranked ordinals 2, 1, 0. With SQL `LIMIT 1`, each returned ordinal 2 of the eligible index despite a closer, incompatible index containing the query vector. These are synthetic observations. Rounding can still change near-ties or erase small components. The cost of normalizing candidates at read time has not been benchmarked. Live corpus behavior, model compatibility, clinical relevance and deployment remain unverified.

### Other registry verification

Run `PYTHON_DOTENV_DISABLED=1 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 python -m pytest -q tests/unit/test_ollama_embedding_provider.py tests/unit/test_registry_ingestion.py`. The [adapter tests](../tests/unit/test_ollama_embedding_provider.py) use synthetic clients and HTTPX mock transport to check request serialization, catalog and response validation, invalidation, cancellation and failure classification.

The [offline coordinator tests](../tests/unit/test_registry_ingestion.py) cover batch preflight, provider responses, deadlines, cancellation and propagation of uncertain writes. The [disposable ingestion suite](../tests/integration/test_registry_ingestion_postgres.py) runs synthetic PDFs through the actual services on the isolated PostgreSQL 17 ORM fixture. It verifies ordered multi-batch output, no open registry transaction during embedding, failed replacement and retry, source and model mismatch, cancellation, duplicate handling and replay after simulated acknowledgment loss.

The [offline publication tests](../tests/unit/test_registry_publication.py) cover activation inputs and retained chunk structure. The [disposable publication suite](../tests/integration/test_registry_publication_postgres.py) exercises competing publishers, lease expiry during chunk locking, changes after successful staging verification, preservation of retained versions, rollback, stale generations and retry after simulated acknowledgment loss. It injects a database error after both writes to verify transactional rollback.

The [offline staging tests](../tests/unit/test_registry_staging.py) check input limits and float32 validation before database access. The [disposable staging suite](../tests/integration/test_registry_staging_postgres.py) uses synthetic manifests and vectors on the reservation fixture's fresh ORM schema. It covers reset isolation, duplicate begin, replay and batch rollback, protected indexes, manifest discrepancies, renewal and expiry during index and chunk lock waits. It does not exercise publication or live readers.

The [offline reservation tests](../tests/unit/test_registry_reservations.py) cover validation and simulate conflicting metadata after a fingerprint match. The [disposable reservation suite](../tests/integration/test_registry_reservations_postgres.py) uses a fresh registry ORM schema, synthetic inputs and independent connections. It observes blocking during duplicate requests, retry races and a failure write waiting past expiry. A test wrapper raises after a genuine commit to simulate a lost acknowledgment. Actual network failures and process crashes remain untested.

The [offline tests](../tests/unit/test_knowledge_registry.py) use synthetic identities and compile DDL without connecting to PostgreSQL. Run with `PYTHON_DOTENV_DISABLED=1 python -m pytest -q tests/unit/test_knowledge_registry.py`.

The [disposable schema tests](../tests/integration/test_knowledge_registry_postgres.py) require separate approval and the existing isolated PostgreSQL 17 fixture. They compare ORM and migration catalogs, exercise constraints and triggers, check rollback on a late object collision and compare three synthetic legacy rows across schema creation. The local PostgreSQL 17.8 run passed all 22 cases. Exact catalog comparison exposed a quoted ORM generation default. The ORM now uses numeric SQL literals for generation and attempts. Column definitions including defaults, constraints, triggers and trigger functions matched after correction. Invalid manifest inserts check named constraints independently of the update guard. Tests also verified first-name retention, lifecycle field updates, rollback and preservation of the three synthetic rows. These tests cannot establish preservation on the application database. See [project state](PROJECT_STATE.md#deployment-and-verification-baseline) for verification status.
