# Model gateway

The [gateway package](../app/backend/model_gateway/) provides contracts,
loop-local execution, optional registry routes and default-disabled legacy
integration. Only offline tests opt in to legacy runtime integration.
Existing commands and direct constructors
retain their original behavior. No registry coordinator, security component or
standalone graph is activated. There is no telemetry store. The separate
[synthetic public FAQ cache](public-cache.md) consumes pinned gateway routes
only in a standalone workflow. No application or legacy gateway path reads
or populates that cache.

## Provider interfaces

[GenerationProvider](../app/backend/model_gateway/contracts.py) accepts a native
input type and returns a native output type asynchronously. Text, structured
evidence and tool-capable chat can retain their own representations.

`OrderedEmbeddingProvider.embed` accepts an ordered tuple of texts. Require
one vector per input in the same order. The structural identity mirrors the
[registry contract](../app/vector_db/registry_ingestion.py). The caller must
check provider, model name, digest, dimension and compatible preprocessing
against the index and validate vectors before use. Protocols alone cannot
verify ordering, identity or results.

Keep existing caller-owned retries, deadlines and leases. Recording multiple
attempts does not authorize retries. Registry adapters require sequential use
per instance, even when a host bounds overall concurrency. Client initialization
and cleanup remain with the existing owners.

## Execution and admission

Create a [Gateway](../app/backend/model_gateway/execution.py) inside its owning
event loop with a trusted primary Route. Call
`await gateway.run(payload, deadline=deadline)` using an absolute, finite
`loop.time()` deadline. A route is a typed async function of native payload
and one Observation. Check the observation before inference, call `begin()`
at SDK entry and confirm dispatch only with evidence. Validate responses
inside the route. Success requires a non-null value and confirmed dispatch.
Consume the native `Result.value` separately from the content-free `Result.record`.
Never serialize or log the full result.

| Policy | Default | Effect |
| --- | --- | --- |
| Active requests | 1 | Safe for sequential adapters. Higher limits require explicitly concurrent routes. |
| Waiting requests | 0 | Reject excess demand immediately. |
| Queue wait | 1 second when enabled | A separate wait cap prevents consuming the entire budget in line. |
| Attempt | 25 seconds | Matches the standalone graph's default model budget. Always capped by remaining time. |
| Primary attempts | 1 | Preserve caller ownership. Explicit range 1–3. |
| Delay before another call | 0.1 seconds | Fixed delay only when another call qualifies and time remains. |
| Public fallback | Disabled | At most one additional attempt. |

Limits cover a single gateway instance on one loop. Share that instance within
its workload. Separate instances, processes and model hosts have independent
capacity. Waiting for admission occurs once. Accepted work holds its slot
through retry delays. A full queue or exceeded queue cap returns `overloaded`.
Expired request budgets return `timeout`. Neither creates a provider attempt
before admission. Closed gateways reject new work.

Only a trusted route's explicit `TransientError` allows another attempt after
local completion. Never classify invalid output, identity failure, cancellation
or timeout as transient. Reuse the original deadline for every call and delay.
If the next delay cannot fit, terminate with timeout. A host must explicitly
bind a compatible `public_fallback` and authorize that individual request via
`public=True`. Never take this flag from user input. Private requests cannot
fall back. Match the exact model label, nonempty digest and dimension. The
host must also approve both destinations, payload format and preprocessing.
No alternative service or outbound routing configuration is provided.

## Cancellation and lifecycle

Caller cancellation propagates with a snapshot on `CancelledError.gateway_record`
when caught inside execution. A self-cancelled provider yields a cancelled result.
Timeout revokes the observation, requests child cancellation and discards late
results. A still-running local task retains its slot until its done callback
consumes any exception and releases capacity. No retry runs alongside it.

Await `gateway.aclose()` before closing the caller-owned client. It stops new
admissions and drains already accepted requests and retained tasks. A permanently
uncooperative task can retain a slot and delay shutdown indefinitely. A blocked
event loop can delay timer delivery. Neither local cancellation nor local task
completion establishes that remote work stopped. Routes must await their own
work and must not spawn detached inference.

## Registry routes

[Route factories](../app/backend/model_gateway/registry.py) require dedicated,
explicitly initialized adapters. Do not share a client or instance with direct
calls or another loop. Overlapping gateway use of one instance fails closed.
Keep existing transport settings and reinitialization rules.

- `embeddings(adapter)` accepts the controlled `nomic-embed-text:latest` label,
  retaining the adapter's expected digest and 768 dimensions. It validates
  vectors at float32 precision without replacing or reordering them. Only an
  existing transient provider error before a decoded inference response is
  eligible for configured retries. A failed post-check discards the result.
- `evidence(adapter)` takes an (instructions, data) tuple. It uses the pinned
  generation profile and returns the original assistant JSON text after the
  generator's checks. The [answer service](knowledge-registry.md#standalone-extractive-answers)
  remains responsible for validating JSON selections and quotations. Generator
  failures are terminal here. Reinitialize an invalidated adapter before reuse.

## Legacy runtime composition

[LegacyGateway](../app/backend/model_gateway/legacy.py) implements the async
LangChain embedding interface and owns lazy LangChain clients. Only trusted
host code may supply a factory before startup. There is no configuration file,
request or CLI switch. Keep the factory and profile configuration fixed for the
whole lifespan. The [offline examples](../tests/unit/test_model_gateway_legacy.py)
use synthetic inputs, an isolated ASGI app, intercepted HTTP and database doubles.

- The API accepts `app.state.model_gateway_factory`. One loop-local owner serves
  [MedicalRAG](../app/backend/services/rag_service.py), chat and every upload.
  The owner can serve embedding-only uploads without a generation setting or
  an initialized vector table. Unsupported profiles fail setup without a
  direct-client fallback. An unavailable RAG service still requires a restart.
- The worker's existing `rag_factory` injection can construct
  `MedicalRAG(gateway_factory=...)` inside its loop. The RAG instance owns this
  gateway. [Durable enrichment](alert-persistence-foundation.md#phase-91d-durable-enrichment)
  retains one inference per durable attempt and its original persistence rules.
- A factory receives the configured host, generation and embedding names.
  The supported names are `llama3.2` and `nomic-embed-text`, each with or
  without the explicit `:latest` tag. The original spelling goes to Ollama.
  A returned explicit latest tag can resolve an untagged request. Missing
  response identity stays unknown. There is no digest verification on these
  legacy calls. Index compatibility still depends on trusted configuration.
  Require an approved HTTP(S) endpoint without embedded credentials, query
  or fragment. Environment proxies and redirects are disabled. No external
  fallback is configured. Host approval remains the operator's responsibility.
  The opt-in gateway sends no Ollama authorization header. Ollama 0.6.1
  uses `OLLAMA_API_KEY` when that header is absent or empty, independently
  of HTTPX proxy settings. The gateway supplies a non-secret, nonempty
  placeholder during construction, disables model checks during initialization
  and removes the placeholder from both HTTPX clients before use. This applies
  to text, tool-capable chat and embeddings. Recheck the constructor and
  client internals when upgrading either SDK. No process environment changes
  are needed. Direct clients and application authentication remain unchanged.
  The [controlled comparison](cache-verification.md#revised-controlled-results)
  independently excludes ambient credentials and guards outgoing requests.

| Path | Opt-in behavior |
| --- | --- |
| Advice and health generation | Async OllamaLLM generation reads the first native generation and returns its text. Existing advice validation and failure codes remain caller-owned. |
| Health and retrieval | Async query and document embedding methods cover PGVectorStore's implicit calls. The opt-in RAG engine uses PGEngine.from_engine on the owner loop because from_connection_string schedules work on a background loop. |
| [Nurse chat](../app/backend/agent/chatbot_graph.py) | A native async ChatOllama node shares generation admission with text, binds the same tools, and preserves AIMessage, tool calls, history and system prompt. Temperature stays 0.1 and num_predict stays 512. |
| [PDF manager](../app/vector_db/ingest_pdf.py) | Each manager borrows the owner for the initialization probe, empty duplicate-check query, ordered document batch and search. Setup retains up to three caller-owned attempts. No manager closes the shared clients. |

Each owner has **two independent gateways**, one for generation and one for
embeddings. Each allows two active calls and two waiters with a one-second wait
cap, one attempt and no fallback. The active count accommodates the existing two
worker slots. This is a local policy choice without throughput measurements.
API and worker limits do not combine into a model-host limit. HTTP connect and
pool timeouts are 10 seconds, read and write timeouts are 90 seconds. Every call
is capped at 90 seconds and uses the earlier applicable
[caller deadline](../app/backend/model_gateway/budget.py). Defaults include
90 seconds per chat or worker generation stage, 16 seconds for the health route
with 5/10-second probes, and 15 seconds for upload setup.

At shutdown both gateways stop admission before clients close. Local tasks
retain slots through cancellation. The API waits within its 15-second RAG
cleanup budget and the worker uses its configured per-resource budget. The
shielded cleanup can outlive that wait. Timeout means incomplete cleanup,
reported via API diagnostics or worker failure. A hung dependency can delay
event-loop termination. No remote termination guarantee follows.

**Limits.** The existing per-session graph cache still captures the first
request's session-bound tools. The model node needs only messages and bound
tool schemas. No change was made to session lifetime, authorization or cache
eviction. Background PDF jobs still lack overall admission and job deadlines.
Synchronous parsing and large document batches remain possible. Standalone
PDF scripts, separately constructed direct clients and non-injected callers
remain outside the gateway. Opt-in synchronous embedding methods fail closed.
The implementation relies on pinned LangChain and Ollama client internals for
embedding options and client closure. Recheck these at dependency upgrades.

## Accounting boundary

[Request](../app/backend/model_gateway/accounting.py) is a final snapshot.
Execution generates a fresh UUIDv4 unrelated to users, patients or sessions.
Each nested attempt inherits that ID, operation and requested model. Ordinals
start at one without gaps. Only failure or timeout can precede another attempt.
Rejected and overloaded requests have no attempts. Success requires a successful final dispatch.
A caller can still fail validation after provider success or time out while
cancelling an attempt.

Use true, false or null for confirmed, absent or uncertain dispatch. Do not
infer remote completion from a local timeout. Attribute models only through
trusted mappings to the closed provider/model labels. The default generation
alias is request-only. Unknown effective identity stays null. Labels do not
verify a model digest or select a runtime model.

| Field | Meaning |
| --- | --- |
| Input and output counts | Independently reported, estimated, unavailable or not applicable. Only reported and estimated counts have integer values, including genuine zero. No total is inferred. |
| Embedding items | Optional positive request batch size. Output token counts are unavailable or inapplicable for embeddings. |
| Elapsed and queue seconds | Local monotonic differences for the whole request, individual attempts and queue wait. Unknown wait stays null. |
| Provider seconds | Optional provider-reported duration converted to seconds separately from local elapsed time. |
| Local energy | Optional measured joules. No monetary charge follows from local inference. |
| Cost | One attribution per attempt. Estimates require a positive pricing revision. Reconciled API amounts require confirmed dispatch and the host's explicit reconciliation assertion based on billing evidence. Evidence stays outside the record. |

Amounts use finite nonnegative Decimal values and an explicit currency
(currently USD or INR). Unavailable and inapplicable costs carry no amount.
No token estimation, billing verification, energy measurement or pricing runs.

Request elapsed time covers admission through the caller-visible outcome.
Attempt elapsed time covers scheduling, catalog checks, SDK calls and validation
up to the observed outcome. Queue and attempt times are portions of the total.
Retry delays and orchestration overhead are included only in the total. Late
cleanup and remote work after timeout are outside it. Provider durations overlap
these local intervals and must never be added to them.
Use the gateway's measured snapshots. The record constructor checks each
interval separately and does not enforce a combined queue and attempt bound
for manually assembled records.

An attempt counts a scheduled adapter invocation. Initialization is separate.
Catalog traffic alone leaves inference dispatch false. Entering the SDK changes
it to unknown until an inference response arrives. A decoded response confirms
dispatch even if later checks fail. Only matching response and catalog checks
establish an effective label. The optional SDK fields `prompt_eval_count` and
generation `eval_count` supply reported counts. Embedding output is inapplicable.
Convert nonnegative signed-64-bit `total_duration` nanoseconds to seconds.
Missing or invalid SDK fields stay unavailable. SDK validation can reject a
response or coerce wire values before observation. This boundary does not
independently validate raw JSON types. Costs remain unavailable.

Keep payloads, vectors, raw provider metadata, exception text, credentials and
domain identifiers outside accounting. Construct records from trusted typed
fields only. Serialize validated snapshots with `dataclasses.asdict`, encoding
UUIDs and decimals as strings for JSON. Do not serialize provider objects or
derive labels from untrusted text. Validation errors use fixed messages.
The host is responsible for policy and metadata provenance.

### Legacy observation boundary

An optional trusted, synchronous, nonblocking `measure(Request)` callback on
LegacyGateway receives only immutable accounting snapshots. The host must
bound any collection. Callback exceptions produce a fixed warning. The gateway
reads text generation information, native chat response and usage metadata,
and SDK embedding responses before vector extraction. It retains the pinned
embedding options, ordered inputs and keep-alive behavior. Vectors must match
batch cardinality and contain 768 finite coordinates. Dispatch remains unknown
when an SDK call fails without a decoded response. Caller budget cancellation
can produce a logical timeout with a cancelled attempt. Energy and cost remain
unavailable. Third-party diagnostics and framework tracing require separate
review before any live use.

## Offline verification

From the repository root in the compatible environment, run

```sh
export SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0
export SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0
export SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0
export PYTHON_DOTENV_DISABLED=1
python -m pytest -q tests/unit/test_model_gateway*.py \
  tests/unit/test_ollama_embedding_provider.py tests/unit/test_answer_evaluation.py \
  tests/unit/test_registry_ingestion.py tests/unit/test_registry_answer.py --tb=short -ra
ruff check app/backend/model_gateway app/vector_db/ollama_*.py tests/unit/test_model_gateway*.py
ruff format --check app/backend/model_gateway app/vector_db/ollama_*.py tests/unit/test_model_gateway*.py
```

[Contract](../tests/unit/test_model_gateway.py),
[execution](../tests/unit/test_model_gateway_execution.py) and
[adapter](../tests/unit/test_model_gateway_registry.py) tests use synthetic
inputs, scripted providers and mock transport. They establish no live service
behavior, clinical quality, operating cost or performance improvement.

### Focused legacy integration checks

Use the same disabled gates and dotenv isolation above. Run these checks
separately from the registry regression suite.

```sh
export LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false
python -m pytest -q tests/unit/test_model_gateway*.py tests/unit/test_api_lifecycle.py \
  tests/unit/test_rag_cleanup.py tests/unit/test_alert_generation.py \
  tests/unit/test_alert_enrichment.py tests/unit/test_enrichment_worker.py \
  tests/unit/test_enrichment_configuration.py tests/unit/test_enrichment_store.py \
  tests/unit/test_diagnostic_privacy.py --tb=short -ra
```

The isolated API tests require working asyncio thread handoffs. A sandbox
stall does not establish a regression or a passing result.
