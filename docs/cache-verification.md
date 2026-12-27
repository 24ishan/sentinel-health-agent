# Controlled public cache verification

**The revised controlled run passed.** Each repeat needs separate approval.
The [standalone cache](public-cache.md) stays disconnected from the application.
The [runtime gateway](model-gateway.md) stays disabled by default. Use only the
four fictional postcard questions and two approved answers. No application
database, migrations, credentials, patient records, sessions, uploads or chat.

## Historical evidence

The original plain-text benchmark used manifest
`2c9f0d1d3c6f917584f1e297b49183f9929f54cc1dd804b7fcf420628201d28d`.
The sanitized report from `sentinel-cache-models-DnRMzd.log` recorded
17 successful generation attempts, nine embedding calls and 54 catalog reads.
All 80 HTTP responses returned 200. Warm-up and all eight outputs in each arm
failed exact-answer validation. B recorded eight misses, zero hits and no
storage failures. Cleanup was verified. The separate four-question diagnostic
classified all four stopped completions as other mismatches. No raw answers
were retained. These results establish a failed validation run, with no
evidence of cache efficiency or the precise wording of the mismatches.

The new manifest is
`f76da375908c0cd83b8fda43e47c033c7781693b746cd6d23ac410d918132bcf`.
Profile settings (constrained decoding), prompt, output schema and validation
policy advance from 1 to 2. The knowledge revision, embedding configuration,
sampling options, question mapping and similarity floor are unchanged.
Old entries are incompatible. Compare only fresh arms under the same manifest.

## Revised controlled results

The separate scripted PG17 check passed in 2.45 seconds with pgvector 0.8.1
(`sentinel-cache-pg-Q7Z5gk.log`). It exercised semantic reuse and conflict
rejection with deterministic vectors, expiry and revision isolation, live TTL
preservation under duplicate writes and bounded cleanup. Fixture teardown
passed. The constrained four-request diagnostic then verified the pinned
generation model and **4/4 exact answers**, with no database or embeddings.

With the revised manifest above, one controlled model comparison passed in
15.56 seconds on disposable PostgreSQL 17.8 and pgvector 0.8.1. Both arms
used the same constrained route. The successful OPEN warm-up is excluded
from the table. All token counts are provider-reported with full coverage
for applicable attempts.

| Measured metric | A · Direct | B · Cache |
| --- | ---: | ---: |
| Valid outputs | 8/8 | 8/8 |
| Generation attempts | 8 | 4 |
| Generation input / output tokens | 820 / 140 | 410 / 70 |
| Embedding attempts | 0 | 4 |
| Embedding input tokens | No calls | 50 |
| Min / median / max latency (ms) | 705.0 / 766.2 / 819.5 | 3.7 / 413.6 / 922.0 |
| Sum of request latencies (s) | 6.110 | 3.514 |

Each variant missed on first use and hit exactly on repeat. Of eight eligible
B requests, four were exact hits (50%), zero were semantic hits and four were
misses. There were no bypasses, rejected candidates or storage errors. Reads
took 77.2 ms in total and embedding operations took 401.1 ms, both included
in B latency. Four avoided generations reduced generation calls and generation
tokens (960 to 480) by 50% each. Total request time fell by 42.5%.
The 46.0% lower median sits between four fast hits
(3.7–5.2 ms) and four slower misses (822.0–922.0 ms). Every miss took longer
than its corresponding direct request.

**Only exact reuse contributed to the observed improvement.** The protocol
requires measuring semantic outcomes at the predeclared 0.95 threshold.
It has no minimum hit-rate target. Scripted correctness does not demonstrate
reuse with live embeddings. The failed plain-text run is excluded from this
comparison. No paid API was used. Local operating cost and energy are unknown.

Including warm-up, all 56 HTTP requests returned 200 (13 chat, 5 embed,
38 catalog). Both pinned identities passed verification. Gateways drained,
the client closed, all pool checkouts returned, the engine was disposed and
no test database sessions remained. The fixture confirmed container and tmpfs
cleanup. A separate ownership-filtered inventory check found no container.
All six gates were disabled after execution.

## Offline rehearsal

From the repository root with the retained environment, run only these checks.

```sh
export SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0
export SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 PYTHON_DOTENV_DISABLED=1
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
../.sentinel-phase12-venv/bin/python -B -m pytest -q -p no:cacheprovider tests/unit/test_cache_benchmark.py --tb=short -ra
../.sentinel-phase12-venv/bin/python -B -m pytest -q -p no:cacheprovider tests/integration/cache_controlled_probe.py --setup-show -ra
../.sentinel-phase12-venv/bin/ruff check tests/cache_benchmark.py tests/integration/cache_controlled_probe.py tests/unit/test_cache_benchmark.py
../.sentinel-phase12-venv/bin/ruff format --check tests/cache_benchmark.py tests/integration/cache_controlled_probe.py tests/unit/test_cache_benchmark.py
```

Expect two skips before fixture setup in the second command. The [unit tests](../tests/unit/test_cache_benchmark.py)
exercise the actual SDK serialization through HTTPX MockTransport and in-memory
doubles. Their synthetic counts and timings are never benchmark evidence.

## Four-request compliance diagnostic

For an independently approved repeat, set `APPROVED_OLLAMA_ORIGIN` to the
approved local HTTP origin in the operator shell. Run this temporary command
from the repository root. All integration gates stay off. No Docker, database,
embedding, warm-up or retry. At most four generation requests and eight
catalog reads. Require four exact matches, a drained gateway and a closed
client before considering a new comparison. Each line reports only a variant,
classification, attempt outcome and input/output token counts.

```sh
env -u OLLAMA_HOST -u OLLAMA_API_KEY PYTHON_DOTENV_DISABLED=1 \
  SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
  SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 \
  SENTINEL_PROBE_ENDPOINT="${APPROVED_OLLAMA_ORIGIN:?explicit owner-approved origin required}" \
  timeout --signal=INT --kill-after=30s 155s ../.sentinel-phase12-venv/bin/python -B - <<'PY'
import asyncio, json, logging, os
logging.disable(logging.CRITICAL)
from tests import cache_benchmark as b

async def check():
    origin = b.local_origin(os.environ["SENTINEL_PROBE_ENDPOINT"])
    guard = b.Guard(origin)  # checks the frozen manifest
    variants = (b.Question.OPEN, b.Question.SHOW, b.Question.CLOSE, b.Question.HIDE)
    step = 0

    async def request(req):
        nonlocal step
        index, phase = divmod(step, 3)
        guard.require(index < 4 and req.headers.get_list("host") == [guard.origin.netloc.decode()])
        guard.require(not any(k in req.headers for k in ("authorization", "proxy-authorization", "cookie")))
        if phase == 1:
            guard.require(req.method == "POST" and req.url == guard.origin.copy_with(path="/api/chat"))
            body = json.loads(req.content, object_pairs_hook=b._object)
            guard.require(b.canonical(body) == b.canonical(b.payload("chat", variants[index])))
        else:
            guard.require(req.method == "GET" and req.url == guard.origin.copy_with(path="/api/tags") and not req.content)
        step += 1

    client = b.AsyncClient(host=origin, trust_env=False, follow_redirects=False,
        timeout=b.httpx.Timeout(20, connect=5, write=5, pool=5),
        event_hooks={"request": [request], "response": [guard.response]})
    passed = 0
    try:
        gateway = b.Gateway(b.faq_route(client))
        try:
            async with asyncio.timeout(120):
                for n, q in enumerate(variants, 1):
                    result = await gateway.run(q.value, deadline=asyncio.get_running_loop().time()+25)
                    attempt, = result.record.attempts
                    guard.require(step == n*3 and guard.responses["200"] == step)
                    guard.require(attempt.effective is b.Model.LLAMA)
                    if result.record.outcome is b.Outcome.SUCCESS:
                        ok = result.value == b.APPROVED[q].value
                        passed += int(ok)
                        status = "exact" if ok else "opposite"
                    else:
                        status = "rejected"
                    print(q.name, status, attempt.outcome.value, attempt.input_tokens.value, attempt.output_tokens.value)
        finally:
            async with asyncio.timeout(15):
                await gateway.aclose()
            print("gateway drained")
    finally:
        async with asyncio.timeout(15):
            await client._client.aclose()
        guard.require(client._client.is_closed)
        print("client closed")
    print("exact", passed, "of 4")
    return passed == 4

try:
    success = asyncio.run(check())
except Exception:
    raise SystemExit("Compliance diagnostic aborted") from None
raise SystemExit(0 if success else 1)
PY
```

## Disposable verification approvals

Require independent review and explicit owner approval **for each command**.
Use a trusted Linux terminal, GNU timeout, the retained environment, a local
Unix-socket Docker context and the already-present `pgvector/pgvector:pg17`
image. No pulls. Run a single node in a fresh process with no extra pytest
options, tracing or rerun plugins. Each dedicated gate defaults off. The
[harness](../tests/integration/cache_controlled_probe.py) checks exclusive
authorization before fixture setup. Neither a general PG17 opt-in nor both
dedicated flags together enable these probes.

Each run owns a new [PG17 fixture](../tests/integration/test_alert_migration.py)
with randomized credentials, label, loopback port and 512 MiB tmpfs. Only its
fresh synthetic database receives the vector extension and the isolated
`sentinel_public_cache.faq` metadata. Verify database and role before DDL,
then empty storage and `vector(768)`. The two runs never share rows.

### 1. PostgreSQL correctness only

Each run requires approval for one disposable instance and cleanup.

```sh
env -u OLLAMA_HOST -u OLLAMA_API_KEY -u PYTEST_ADDOPTS PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHON_DOTENV_DISABLED=1 \
  SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
  SENTINEL_TEST_CACHE_PG=1 SENTINEL_TEST_CACHE_MODELS=0 \
  timeout --signal=INT --kill-after=180s 720s ../.sentinel-phase12-venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  tests/integration/cache_controlled_probe.py::test_cache_postgres --tb=short -ra
```

No model client. Scripted unit vectors and approved answers exercise OPEN
generation, exact OPEN, semantic SHOW, and a conflicting CLOSE at identical
similarity that must force SHOW generation. A separate query checks cosine
distance 0.4 within tolerance. Verify namespace, settings and revision
isolation, refusal to relabel an old entry, expired-row exclusion and
replacement. Race two insertions, then race two longer TTLs against the
winner. Either first writer can win. Verify one unchanged live row and
bounded deletion of 65 expired rows in batches of 64 and one. Concurrent
tasks test the resulting invariant without proving a particular lock order.

### 2. Model comparison

Review the correctness run, cleanup and four-question compliance check first.
Separately approve another disposable instance, the exact trusted local
Ollama origin, both installed models, the frozen inputs, call ceilings and
time budget. Supply
`APPROVED_OLLAMA_ORIGIN` in the operator shell as an explicit
`http://<loopback-or-RFC1918-IPv4>:11434` origin with no trailing slash.
HTTP provides no endpoint authentication. Use an isolated trusted host
serving local weights only. No service startup, downloads or remote relay.

```sh
env -u OLLAMA_HOST -u OLLAMA_API_KEY -u PYTEST_ADDOPTS PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHON_DOTENV_DISABLED=1 \
  SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
  SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=1 SENTINEL_PROBE_ENDPOINT="${APPROVED_OLLAMA_ORIGIN:?explicit owner-approved origin required}" \
  timeout --signal=INT --kill-after=180s 1200s ../.sentinel-phase12-venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  tests/integration/cache_controlled_probe.py::test_cache_models --tb=short -ra
```

| Installed tag | Required SHA-256 |
| --- | --- |
| `nomic-embed-text:latest` | `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f` |
| `llama3.2:latest` | `a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72` |

The [protocol](../tests/cache_benchmark.py) pins the catalog, profile, ordered
requests, payloads and similarity floor in a manifest. Use the sequential
registry encoder with one raw question and truncation disabled. Warm-up and
both arms use the same benchmark-only chat route. Its Ollama `format` schema
requires a JSON object with exactly one string field, `answer`, constrained
to both approved article texts for every question. No evidence selection,
tools or streaming. Temperature 0, seed 42, context 2048, prediction limit 64.

After model and completion checks, decode the complete JSON object. Reject
duplicate keys, missing or extra fields, invalid types and non-enum strings.
Malformed output fails the gateway attempt while preserving available usage.
A well-formed opposite choice succeeds at the provider boundary and fails
question-specific validation in either arm. Compare decoded text exactly,
including punctuation. Never repair, strip, repeat or substitute an answer.
Neither failure can publish an entry. Record status and counts only.

- **Warm-up** uses OPEN for one embedding and one generation outside the cache.
  Record separately and exclude both from arm summaries.
- **A** uses direct gateway generation without any cache call or query embedding.
- **B** uses PublicFAQ with an initially empty PostgresCache, exact lookup,
  then embedding and semantic lookup on exact miss. Require cosine similarity
  at least **0.95**, compatible fresh entries and unanimous approved article
  equivalence. A conflict vetoes reuse. Generate on miss. Never tune after
  observing results or presume any semantic hits.
- Run **OPEN A/B, SHOW B/A, CLOSE A/B, HIDE B/A**, then repeat that sequence
  once. One request at a time, eight measured per arm. The order balances
  first position overall but retains question-specific order and server
  warm-state effects. Do not flush provider caches or control model residency.

| Maximum calls | Chat POST | Embed POST | Catalog GET |
| --- | ---: | ---: | ---: |
| Initialization | 0 | 0 | 2 |
| Warm-up | 1 | 1 | 4 |
| A | 8 | 0 | 16 |
| B | 8 | 8 | 32 |
| Total | 17 | 9 | 54 |

The guard permits at most 80 HTTP requests. Require the pinned tag and digest
before and after each POST and check the returned model tag. Catalog checks
cannot prove atomic identity during inference. Check origin, host, method,
ordered path, canonical body and absence of credentials and cookies.
Disable redirects and environment proxies. No retries or fallback.
A response status other than 200, identity drift, storage failure, transport
failure or schedule discrepancy invalidates the run. Output mismatches remain
in the comparison and fail the final test even if the schedule completes.

## Time limits and cleanup

HTTPX connect, write and pool timeouts are 5 seconds each, read timeout 20.
Gateway attempts have a 25-second cap within a single 60-second slot budget.
The model phase including initialization has a 600-second cooperative timeout.
Allow 120 seconds each for schema setup and scripted checks, 15 seconds each
for gateway drain, client closure and engine disposal. Fixture Docker commands
have 45-second limits and readiness has a 40-second budget. The command
watchdogs interrupt at 720 and 1200 seconds respectively with 180 seconds
of kill grace, giving nominal outer caps of **15 and 23 minutes**. Local
termination cannot prove remote inference stopped or cleanup succeeded.

Verify gateway drain and HTTPX closure where applicable, no outstanding pool
checkouts, engine disposal and zero remaining client sessions in the test
database via a separate closed observer. The JSON precedes fixture teardown.
Require one passing test and the fixture's final container and tmpfs cleanup
confirmation. For failure, interruption or missing teardown evidence, stop
without retry. Retain the exact fixture name and label token from the owned
run. Independently verify absence with the local Docker inventory filtered by
both `sentinel.alert-test=<token>` and `alert-test-<token>`. If ownership
is uncertain, report it and obtain additional authorization before cleanup.
Do not remove unrelated resources or stop the existing Ollama server.

## Sanitized report contract

Read the single `CACHE_PROBE` JSON line separately from fixture diagnostics.
No raw prompts, answers, vectors, endpoints, secrets or exception strings.
Partial reports are diagnostic only. A missing field never implies success.

| Fields | Meaning |
| --- | --- |
| `mode`, `complete`, `pgvector`, `engine_disposed`, `pool_returned`, `no_remaining_sessions` | Run type, scenario completion and observed database lifecycle. Completion alone does not establish output validity or fixture teardown. |
| `reuse_and_conflict`, `expiry_and_isolation`, `live_ttl_preserved`, `bounded_cleanup` | Scripted database checks that reached their success conditions. |
| `manifest`, `threshold`, `wire`, `responses`, `gateways_drained`, `client_closed`, `outputs_valid` | Model protocol identity, guarded request counts by operation, HTTP status counts, cleanup and validation including warm-up. Hook counts alone cannot establish delivery. |
| `warmup`, `rows[]` | Ordered arm, variant label, elapsed seconds, validity, final outcome, optional cache decision, lookup seconds, rejection counts, avoided generation and storage failure. |
| `generation`, `embedding` per row | Null when no attempt. Otherwise requested and verified effective model, dispatch evidence, attempt outcome, local gateway and attempt times, optional provider duration, input/output counts and source. |
| `A`, `B` | Requests, valid, failed, min/median/max seconds across all measured outputs, per-operation model, attempts, elapsed seconds, input/output source coverage, reported subtotal and complete total. |
| `B.cache` | Exact, semantic, miss, bypass and incomplete counts. Combined, exact and semantic rates each divide by B requests excluding bypasses, null for no eligible requests. Count rejected contenders separately. Avoided generation requires accepted reuse with generation authorized. |
| `comparison` | B minus A median seconds and generation attempts. Interpret with failures and embedding overhead. |

Monotonic request time includes validation and any storage write. Lookup time
covers reads. Embedding gateway time includes identity checks. These overlap
the request total. Ollama duration is provider-reported. Count reported tokens
even on failed validation. Preserve missing values as null and embedding output
as not applicable. Only produce a complete total with full reported coverage.
No token estimates. The approved local protocol uses no paid API. Estimated
API and reconciled billed costs, local energy and operating costs remain null.
For a future priced API, sum per model and operation
`(input_tokens × input_rate + output_tokens × output_rate) / rate_unit`
using complete applicable usage, explicit currency, versioned rates and any
separately priced categories. Reconciliation requires billing evidence.

Eight observations per arm support descriptive comparison only. No reliable
tail latency, monetary savings, clinical accuracy, general semantic equivalence,
production performance or deployment readiness follows from this fixed FAQ.
