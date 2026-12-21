# Standalone agent orchestration

[Orchestrator](../app/backend/orchestration/graph.py) runs one async LangGraph agent with injected synthetic adapters. The live chatbot still uses its own graph and local StructuredTools. The optional conversation store requires an injected PostgreSQL session factory. Nothing connects on import. The optional MCP executor targets a fictional fixture only. The package has no FastAPI registration, knowledge retrieval or live model connection.

## Trust and ownership

A trusted host supplies the frozen [Scope](../app/backend/orchestration/contracts.py) separately from a Turn. Only synthetic hosts are currently supported. The [standalone authorization service](authorization.md) derives this scope from an independently established principal and trusted membership, role and patient-access facts. The [combined test driver](authentication.md#combined-security-verification) resolves identity through the standalone JWT verifier and binding reader. Live provider integration remains pending. Never build permissions from model output, a conversation handle or a request's patient ID.

A handle must be a canonical lowercase hyphenated UUIDv4 string. Both the graph and the session coordinator validate handles before invoking a reader. A raw graph without a handle starts empty. A handle without a reader is denied. The async HistoryReader receives the trusted scope and handle and returns up to 32 immutable text entries or None for denial. Use Conversations for durable turns. Its per-turn reader acquires a lease instead of using the graph's default reader.

The compiled graph carries only control flow in its channels. Each run receives fresh runtime context, counters, evidence, call IDs and ledger. Adapters must be concurrency-safe, implement native async operations without hidden retries, close their own resources and keep sensitive payloads out of logs and tracing.

### Message and history text integrity

The standalone graph requires an exact Python `str` message. A different type returns `UNSUPPORTED`. More than 1,024 characters returns `BUDGET_EXHAUSTED` before encoding. Embedded NUL or failure to encode strictly as UTF-8 returns `UNSUPPORTED` before routing, history acquisition or model dispatch. Empty and whitespace-only messages still request clarification. Routing normalizes only for matching and the prompt retains the original message.

A reader returning `None` denies access. Other results must be a tuple of at most 32 exact strings. Invalid shape yields `DEPENDENCY_FAILURE`. Before the first model call, the graph checks the combined context size first, so even malformed text over budget yields `BUDGET_EXHAUSTED`. It then checks history once for NUL and strict UTF-8 encodability using the same [text validator](../app/backend/orchestration/policy.py). Invalid text yields `DEPENDENCY_FAILURE` without model or tool execution. The session coordinator skips publication and attempts normal lease release. Blank entries and odd-length tuples from custom readers are preserved exactly. Durable checkpoint pair rules remain separate.

## Routing and invocation

[Routing](../app/backend/orchestration/policy.py) case-folds and normalizes whitespace before exact matching.

| Command | Candidate tools |
| --- | --- |
| profile | get_patient_profile |
| history | get_medical_history |
| recent alerts | get_recent_alerts |
| summary | All three |

Empty input, help, patient and more request clarification. All other commands including knowledge queries are unsupported. Intersect candidate tools with frozen scope permissions and the host's enabled subset of the Tool enum. An empty intersection denies the turn. Summary can use a partial intersection. These commands provide predictable routing only. They do not establish clinical safety or prevent prompt injection.

The model receives a Prompt containing the command, bounded history, permitted tool names and current observations. Its adapter returns exactly one of these shapes.

```json
{"text":"","calls":[{"id":"c1","name":"get_recent_alerts","args":{"limit":5}}]}
```

```json
{"text":"Synthetic summary","calls":[]}
```

Call IDs must be unique throughout the turn and contain 1–64 ASCII letters, digits, underscores or hyphens. Profile and history require empty argument objects. Alerts allow only a strict integer limit from 1 through 20, default 5. Unknown or disallowed tools and extra argument keys including identity overrides are denied. Invalid shapes, types, limits, IDs and empty answers are invalid model output. Validate the full batch before sequential dispatch. The executor receives the entire original Scope on Invocation, including the authorized patient. The model never sets scope fields. Synthetic text still needs separate privacy controls before any real use.

## Bounds and outcomes

- Default limits are 3 model attempts, 4 tool attempts and 12 graph steps. Each entered model node or tool batch node costs one step. Routing, edges, START and END cost zero. LangGraph's secondary recursion limit is the step allowance plus two.
- Equality is allowed. Before dispatch, reserve capacity for the complete batch, its tool node and a subsequent model node. A batch on the last model attempt is refused. Attempt counters advance immediately before adapter calls, including failures. No retries. A failing member stops the batch.
- The 60-second monotonic deadline starts before history acquisition. Each model or tool gets the smaller of remaining time and 25 or 10 seconds respectively. Expiry exhausts the budget. An adapter's own early timeout is a dependency failure. Caller cancellation propagates. Checks before and after awaits guard against late results. Cancellation is cooperative and cannot force remote termination or handle an adapter deliberately clearing cancellation state.
- Limits use Python characters. Allow 1,024 input characters, 4,096 per tool result or model text, and 16,384 combined for message, history and observation results, IDs and names. Fixed schema and adapter formatting overhead are excluded. Adapters must enforce transport byte limits before decoding. More than 32 proposed calls in one response are rejected in aggregate to bound ledger allocation.
- Outcomes distinguish success, clarification required, unsupported, denied, budget exhausted, invalid model output and dependency failure. Only success carries answer text. Each answer needs at least one nonblank accepted tool result from this turn. This does not prove grounding, completeness or accuracy.
- Requests count all list entries. Ledger entries begin rejected until attempted and finish completed or failed. Unattempted entries include a stopped batch's remaining members. Rejected count equals requests minus attempts. Unknown names are never echoed. tools_used includes successful executions in order, including repeats and successful calls before a later failure.

### Tool-result and final-answer text integrity

After strict type and character-limit checks, the [graph](../app/backend/orchestration/graph.py) uses [valid_result_text](../app/backend/orchestration/policy.py) before accepting an observation or final answer. Text must be nonblank, contain no NUL and encode strictly as UTF-8. Accepted text retains all whitespace and Unicode characters exactly.

- An oversized tool result exhausts the budget before encoding. Other invalid tool text causes dependency failure. The attempted entry fails, earlier completions remain recorded and the remaining calls stay rejected. No further model call occurs.
- Invalid or oversized final text yields invalid model output without answer text. The coordinator skips publication, attempts normal lease release and preserves the previous completed checkpoint.

These structural checks do not establish trust in retrieved content or prevent semantic prompt injection or sensitive disclosure. Grounding and clinical correctness require separate controls.

### Host-selected answer mode

For standalone synthetic use, the trusted host imports `OutputMode` from [contracts.py](../app/backend/orchestration/contracts.py) and constructs the graph with the desired policy.

```python
agent = Orchestrator(model, execute, enabled=enabled, output_mode=OutputMode.EXTRACTIVE)
```

Omitting the keyword retains `OutputMode.FREE_TEXT` for compatibility. This requires accepted current-turn evidence but permits independently authored text. Only enum members are accepted. Raw strings, booleans and None raise TypeError at construction. The graph snapshots the selection per turn. There is no override in the request, prompt content, tool output or model response.

In extractive mode the existing final text must occur as one contiguous span exactly once across all accepted observations in this turn, including earlier batches and overlapping occurrences. [extract_answer](../app/backend/orchestration/policy.py) returns the matching source slice without trimming, case folding or Unicode normalization. History contributes no matches. A historical answer may qualify again if it occurs uniquely in fresh evidence.

Missing or ambiguous matches yield `INVALID_MODEL_OUTPUT` without answer text, retry or fallback. Completed tool entries remain recorded. The coordinator skips publication and attempts normal lease release. On success the excerpt itself can enter history as the answer, potentially carrying sensitive data or instructions into later turns.

This establishes textual provenance only. For example, “available” occurs uniquely in “not available”. A quoted instruction can also pass. Selection does not establish relevance, completeness, truth, clinical correctness, privacy or resistance to prompt injection. Scripted models test deterministic checks only. Before any application activation, explicitly select and enforce an approved output policy and resolve disclosure and retention requirements. The compatibility default supplies no extraction guarantee.

## Completed-turn checkpoints

[Conversations](../app/backend/orchestration/sessions.py) coordinates [ConversationStore](../app/backend/orchestration/conversation_store.py) and Orchestrator. LangGraph channels contain only routing state. The application persists completed command and answer pairs and begins each new turn from the last committed history. There is no native LangGraph saver, graph replay or mid-turn resumption.

The host owns the async engine and session factory. Each store call owns one short READ COMMITTED transaction and closes its session. [Migration 004](../migrations/004_agent_conversations.sql) is the sole schema definition. It creates a standalone table and identity guard in one transaction with no dependency on registry migration 003. There is no startup or ORM bootstrap. No live migration is authorized.

### Operations and access

- `create(scope)` generates a random UUIDv4 and creates an active row with empty history and generation zero. Supply a freshly authorized nonempty scope whose permissions are all enabled. Narrow the trusted scope before creation when appropriate.
- `load(scope, handle)` returns the last completed generation and immutable history even during a new turn. Match the active row on handle, organization, principal, patient and exact sorted permission set. A permission change in either direction requires a new conversation. Unknown, inactive and mismatched handles share the same denial. Lifecycle calls raise SessionError with a closed status code.
- `run(Turn(message, handle), scope)` requires a handle. Routing and capability checks precede lease acquisition. Only completed successes can publish. Keep at most 16 complete pairs and 8,192 characters by discarding oldest whole pairs. No raw tool observations, model requests or partial responses are checkpointed. Answers and commands themselves can contain sensitive data.
- `clear(scope, handle)` increments generation, removes history and ownership of the lease, and permanently retires the handle. A repeat is denied. The identity tombstone remains. A clear serialized after publication erases that checkpoint. A clear serialized first fences the writer. Already returned snapshots and in-flight inference cannot be recalled.

The trusted host must reauthorize every operation. Revoked or narrowed permission sets cannot load prior content. There is no live entitlement lookup during an immutable turn. Revocation while a turn runs requires external invalidation. Retention periods, tombstone disposal, backup erasure, encryption, access auditing and real authorization remain unresolved. Use synthetic data only.

### Transaction and recovery rules

1. A short row lock serializes claims. An available or expired row receives a new token, incremented generation and 75-second lease using PostgreSQL time. An existing live lease yields BUSY. Unrelated handles use independent rows. The store allows five seconds per operation with a two-second PostgreSQL lock timeout. Lock or transport failures are dependency failures.
2. Commit acquisition before invoking any model or tool. The durable turn deadline starts before acquisition and covers publication, capped at 60 seconds. No lease renewal or transaction spans inference. Expiry permits takeover, even if old remote work continues.
3. Reacquire the row lock, derive the next history from the stored row and check active scope, generation, token and strict unexpired database time in the final UPDATE. This statement is the ownership decision point. Commit history, completed generation and lease removal together. A stale writer gets OWNERSHIP_LOST and no answer.
4. A failure or cancellation before publication leaves the checkpoint intact. Attempt only a fenced release with up to two seconds of additional cleanup. If the process exits, the release fails or acquisition acknowledgement is lost, allow expiry and reclaim. Generation gaps are expected.
5. A rollback before commit preserves the previous checkpoint. After publication starts, never issue a compensating write or automatically retry. A missing acknowledgement yields PUBLICATION_UNKNOWN without answer text. Cancellation propagates and can race commit. In either case the complete pair may already be durable. Reload with fresh authorization and inspect completed generation and history before deciding whether a new turn is needed. There is no exactly-once client retry guarantee. A lost create acknowledgement can leave an orphan row and an uncertain clear must be treated as inaccessible until rechecked.

## Standalone turn audit metadata

The optional [project_turn(operation_id, outcome)](../app/backend/orchestration/audit.py) function builds a frozen, in-memory `TurnAudit`. The trusted host generates a fresh `uuid.uuid4()` for each operation. The function requires an actual version-4 UUID object. Type and version checks cannot establish randomness, uniqueness or trusted origin. There is no global identifier registry.

Supply the returned `Orchestrator.run()` outcome for a raw graph turn. Graph success says nothing about durable publication. For coordinated turns supply only the final `Conversations.run()` outcome, preserving `OWNERSHIP_LOST` and `PUBLICATION_UNKNOWN`. If cancellation propagates there is no returned outcome to project. Cancellation auditing needs a separate lifecycle boundary.

The only fields are `operation_id`, terminal `status`, model attempts (`models`), graph `steps` and tool counts (`requests`, `attempts`, `rejected`, `completed`, `failed`). Rejections equal requests minus attempts, including oversized batches without individual records. Completed plus failed must equal attempts. Nonterminal records, invalid types and inconsistent counts raise a fixed, content-free ValueError. The function neither reads answer text or tool names nor derives rejection reasons.

The projection has no sink or execution hooks. It supplies no durable audit trail, authentication or authorization event recording, human review enforcement, delivery, integrity guarantees, retention or access controls. Counts and correlation IDs can be linkable. It provides neither anonymization, complete security accountability nor protection against a malicious trusted host.

Run the [projection checks](../tests/unit/test_agent_audit.py) with the synthetic graph and coordinator suites from the repository root.

```sh
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 ../.sentinel-phase12-venv/bin/python -m pytest -q tests/unit/test_agent_audit.py tests/unit/test_agent_orchestration.py tests/unit/test_agent_sessions.py --tb=short -ra
```

## Offline verification

From the repository root with existing development dependencies, run

```sh
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 python -m pytest -q tests/unit/test_agent_orchestration.py tests/unit/test_agent_sessions.py --tb=short -ra
ruff check app/backend/orchestration tests/unit/test_agent_orchestration.py tests/unit/test_agent_sessions.py tests/integration/test_agent_conversations_postgres.py
ruff format --check app/backend/orchestration tests/unit/test_agent_orchestration.py tests/unit/test_agent_sessions.py tests/integration/test_agent_conversations_postgres.py
```

Offline doubles check graph behavior, SQL construction and scripted transaction outcomes. They cannot establish PostgreSQL syntax, lock behavior, restart safety or real cancellation during COMMIT. The legacy regression modules are tests/unit/test_api_lifecycle.py and tests/unit/test_alert_readers.py.

## Controlled PostgreSQL verification

Only after independent review and separate explicit authorization, use the [owned PG17 fixture](alert-persistence-foundation.md#phase-91c-verification) with its pre-existing local image, generated credentials, verified random loopback mapping and tmpfs storage. Never substitute an application URL or run migration 004 manually against an existing database.

```sh
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 python -m pytest -q tests/integration/test_agent_conversations_postgres.py --tb=short -ra
```

The suite checks transactional migration rollback, unrelated row preservation, owner guards, independent connection contention, clear and expiry fencing, deferred commit failure and recovery after a spawned writer exits with an outstanding claim. It advances expiry in the disposable row. Verify fixture teardown separately from test assertions. This does not simulate a database crash, real transport loss or deployment. Real stdio verification and application activation require separate authorization.

### Controlled PostgreSQL results

Independent ChatGPT source review identified no blocking defects in the Phase 11.2 implementation. A subsequent sixth case added the real coordinator and bounded LangGraph path with synthetic model and tool doubles. The focused suite passed **6/6 in 3.39 seconds** on disposable PostgreSQL 17.8. No implementation or migration corrections were required.

- Migration 004 committed on fresh databases, preserved an unrelated synthetic row and rolled back under injected failure. Ownership guards and changed-scope denials passed.
- Competing connections produced one lease and one busy response. Forced expiry allowed takeover and rejected late publication. Clearing prevented stale publication and reactivation. A deferred commit failure preserved both the previous checkpoint and lease.
- A spawned writer committed a turn and exited with a second claim outstanding. A fresh store recovered the first pair and reclaimed the orphan after simulated expiry.
- A new coordinator, graph, store and engine loaded the first successful pair. Both subsequent model calls received that history. Tool failure preserved the checkpoint. Cancellation during a blocked tool propagated and permitted immediate generation-four reacquisition without forced expiry. The completed generation remained one.

The writer joined with exit code zero. The fixture verified removal of its uniquely labelled loopback container and tmpfs. A follow-up check found neither the container label nor the writer PID. These results cover synthetic workloads on one disposable server. They do not establish wall-clock lease timing, crash durability, cancellation during commit, lost acknowledgements over a real network, clinical correctness or application readiness.

## Synthetic MCP executor

The [adapter](../app/backend/orchestration/mcp_adapter.py) uses [mcp 2.4.0](https://pypi.org/project/mcp/2.4.0/) directly. It requires Python 3.11 or newer. See the tagged [client documentation](https://github.com/modelcontextprotocol/python-sdk/blob/v2.4.0/docs/client/index.md), [session implementation](https://github.com/modelcontextprotocol/python-sdk/blob/v2.4.0/src/mcp/client/session.py) and [SDK reference](https://py.sdk.modelcontextprotocol.io/). The plain SDK needs no CLI extra or LangChain adapter. On Python 3.11 its Pydantic minimum is 2.12.0 and Sentinel pins 2.12.5. A fresh development install and pip check passed on Python 3.11.14. Transitive packages remain subject to resolver changes.

Inject MCPExecutor as the Orchestrator executor with the host's enabled tool set. The graph still validates the full batch, route, trusted permissions, tool arguments and budget first. The executor independently checks enabled tools and the full immutable scope. Only demo-org, demo-nurse and demo-patient are accepted. Those three identity values come exclusively from the trusted scope. Permissions stay local. Only the alert tool takes a limit (strict integer 1–20). These fictional constants provide no authentication.

Each accepted call owns one stdio transport and ClientSession. The low-level session performs the 2025-11-25 initialize handshake and avoids high-level automatic resubmission. Require tools capability and a single complete listing of the three approved names with exact local input schemas, no execution extensions and no output schemas. Discovery cannot add permissions. Ignore server descriptions. Send one tools/call and accept only a complete, successful, single nonblank text block of at most 4,096 characters without structured output. Tool errors and operational failures produce no evidence. Adapter errors use fixed messages.

Linux only. The command is the absolute current interpreter with isolated mode and bytecode writes disabled, running the fixed [read-only fixture](../tests/fixtures/synthetic_mcp_server.py) from its directory. SDK 2.4.0 merges environment overrides with six inherited Linux defaults. All six are replaced, stderr is discarded and no application settings are passed. Recheck inheritance on SDK upgrades. This assumes a trusted checkout and interpreter. Process isolation here does not restrict filesystem or network access by malicious code.

The ten-second adapter timeout includes initialization, discovery and execution. The graph can impose a shorter deadline. Cancellation propagates through nested context managers. Cleanup can exceed the deadline. Application validation occurs after SDK decoding and cannot bound transport bytes, parser memory, SDK logging or subprocess resource usage. No pooling, remote transport, database or production deployment is involved.

### MCP verification

In a new disposable Python 3.11 virtual environment with its interpreter selected, run these dependency and offline checks.

```sh
python -m pip install --dry-run -r requirements-dev.txt
python -m pip install -r requirements-dev.txt
python -m pip check
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 python -m pytest -q tests/unit/test_agent_mcp.py tests/unit/test_agent_orchestration.py tests/unit/test_api_lifecycle.py --tb=short -ra
ruff check app/backend/orchestration/mcp_adapter.py tests/fixtures/synthetic_mcp_server.py tests/unit/test_agent_mcp.py tests/integration/test_agent_mcp_stdio.py
ruff format --check app/backend/orchestration/mcp_adapter.py tests/fixtures/synthetic_mcp_server.py tests/unit/test_agent_mcp.py tests/integration/test_agent_mcp_stdio.py
```

The unit suite registers SDK descriptors in memory and substitutes sessions and transport. After independent review and separate explicit authorization only, the following tests start a local fixture for each of the three tool calls and a fourth child for cancellation after real discovery. The cancellation test pauses the client before dispatch. It checks transport disposal without attempting to interrupt an executing tool.

```sh
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=1 python -m pytest -q tests/integration/test_agent_mcp_stdio.py --tb=short -ra
```

### Combined verification

Only with separate authorization for both stdio and disposable PostgreSQL, use the [PG17 safeguards](#controlled-postgresql-verification) and run just the combined scenario.

```sh
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=1 python -m pytest -q -s tests/integration/test_agent_standalone.py --tb=short -ra
```

The scenario uses the same owned database fixture and migration 004 with a synthetic model. It does not select the six conversation cases. The [child observer](../tests/integration/agent_stdio_support.py) wraps the actual pinned SDK process factory, verifies return codes and checks Linux process disappearance. Recheck that hook on SDK changes. Verify the fixture's container and tmpfs teardown message.

For the full offline regression in the same environment, disable every integration flag.

```sh
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 python -m pytest -q tests/unit --tb=short -ra
python -m pip check
ruff check .
ruff format --check .
```

### Controlled Phase 11 results

Independent ChatGPT review approved the standalone synthetic Phase 11.3 source before the added cancellation and combined checks. A fresh Python 3.11.14 environment installed the pinned development requirements including mcp 2.4.0. No existing pins changed.

- **Real stdio** passed both cases in 4.12 seconds. Three independent sessions completed initialization, tools capability and manifest checks, invocation and exact fictional response assertions for profile, history and recent alerts. Cancelling a fourth session after discovery propagated caller cancellation and disposed of the live child. No remote tool was running during cancellation.
- **Combined execution** passed one case in 5.90 seconds. Migration 004 ran in a fresh owned PostgreSQL 17.8 database. The bounded graph used a synthetic model and real MCP profile observation to publish generation one. A new engine, store, coordinator and graph recovered the exact pair with no current observations. An unauthorized history request produced DENIED with zero attempts, no second executor call or child and an unchanged checkpoint.
- **Cleanup** verified exit code zero and process disappearance for all five children. The fixture verified disposable container and tmpfs removal. A follow-up check found no owned label or recorded process. The six earlier PostgreSQL cases retain their separate evidence.
- **Offline regression** passed all 1,204 tests in 15.71 seconds. Pip reported no broken requirements. Repository-wide Ruff lint and formatting passed across 124 files.

These local runs establish synthetic protocol and persistence behavior only. Clinical quality, live model behavior, authentication, patient authorization, real-world cancellation, production deployment and hosted CI remain outside this evidence. The existing chatbot and application database were not activated or migrated.
