# Standalone public FAQ cache

**Synthetic scope only.** The [workflow](../app/backend/public_cache/workflow.py)
demonstrates reuse for a fictional postcard gallery. No application path imports
it. The [controlled benchmark](cache-verification.md#revised-controlled-results)
used a disposable schema. Scripted vectors exercised semantic reuse. Only
exact hits were observed with live models. No cache schema has been applied
to the application database.

## Trust boundary

The host selects a member of the closed [Question catalog](../app/backend/public_cache/catalog.py)
for a public operation with no patient, conversation, session, grant or user
context. A raw string (even an exact question), a public flag, an uploaded
document or an object carrying extra context is ineligible. Do not convert
untrusted inputs to catalog members automatically. Chat, alerts, patient
knowledge retrieval, legacy RAG and PDF processing remain excluded.

The host supplies a fixed profile, a minimum cosine similarity and compatible,
dedicated model routes. It must authorize the input, context, prompt, model
settings, preprocessing and validation policy together. The four variants and
two public articles are code-owned. Generation is disabled unless the host
explicitly allows it at construction. Only a byte-for-byte match with the
approved answer text can be published. Stored article IDs resolve to current
catalog literals. No free-form provider output is returned from storage.

## Lookup and validation

1. Reject ineligible requests before storage or provider access. Look up the
   exact variant within an immutable profile. Recheck scope, creation, expiry
   and the approved question-to-article mapping. A valid hit uses no model.
2. After an eligible exact miss, embed the approved variant once. Require the
   pinned embedding identity and one valid, nonzero 768-dimensional vector in
   float32 precision. Legacy unpinned routes cannot participate.
3. Retrieve at most four compatible rows in ascending cosine-distance order,
   with variant as a stable tie-breaker. The bound covers the entire fixed
   catalog. Compare `1 - distance` to the explicit inclusive minimum. Recheck
   all contenders. Every qualifying row must be fresh, be a different variant
   and independently map to the requested article. A conflict vetoes the set.
4. On a miss, generate only when authorized and time remains. Check the
   effective generation identity and exact approved text before returning it.
   Publish only when the vector is valid and storage has not failed. A cache
   outage cannot turn a rejected generation into an answer.

**Synthetic example.** OPEN and SHOW both refer to opening the gallery. CLOSE
and HIDE refer to closing it. A nearly identical vector for CLOSE cannot answer
OPEN. A mixture of both groups above threshold forces a miss. The test value
0.95 is a fixture choice with no production safety claim. For this finite FAQ,
a canonical key per approved group would be simpler and avoid query embeddings.
The demonstration does not establish semantic equivalence for arbitrary text.

## PostgreSQL storage and retention

[PostgresCache](../app/backend/public_cache/postgres.py) accepts a caller-owned
async session factory. Its independent SQLAlchemy Core metadata declares
`sentinel_public_cache.faq`. There are no application metadata registrations,
foreign keys, migration hooks, automatic DDL, engine creation or startup tasks.
Each disposable verification needs an explicitly provisioned schema,
pgvector extension, appropriately scoped role and the separately reviewed DDL.

PostgreSQL and pgvector reuse existing dependencies, transactional uniqueness
and cosine distance. Redis could provide native TTL and eviction with separate
capacity, but would require another service, client and vector-search setup.
No approximate vector index is needed for four variants per profile.

- The primary key indexes namespace, knowledge revision, compatibility
  fingerprint and variant. The fingerprint covers the catalog, namespace,
  revision, provider/model labels and digests, preprocessing, generation
  settings, prompt, output schema, validation policy and language. The vector
  dimension is fixed. Only the host can attest that the versions describe
  the supplied routes. A catalog or policy change requires a new profile.
- In-flight work keeps its starting profile. A writer cannot relabel an old
  entry under a new revision. An older host may still write its own isolated
  rows. Retire obsolete hosts and never reuse a revision for different material.
- A conditional PostgreSQL insert replaces only an expired, older row under
  the identical key. Duplicate writers cannot extend a live entry's TTL.
  They can still perform duplicate generation. There is no distributed lock.
- Reads require creation at or before the current time and expiry strictly
  after it, in SQL and again in the workflow. Maximum lifetime is one hour,
  without sliding refresh. Keep host and database UTC clocks aligned.
- One profile admits at most four live rows. Expired rows remain physically
  present until explicit cleanup. A maintenance call to `purge_expired` targets
  up to 64 expired rows in one namespace across revisions, rechecking expiry
  on deletion. A future operator must repeat bounded batches, monitor backlog
  and limit profile churn. No automatic cleanup or global disk cap exists.

## Deadlines and accounting

Supply a finite absolute event-loop deadline. Reads, embedding, validation,
generation and optional publication share that budget. The [gateway](model-gateway.md)
also limits each model operation to one attempt with its default 25-second cap.
Storage errors or unusable embeddings can fall through to permitted generation.
Cancellation propagates with a content-free `cache_record` when intercepted.
Late results are discarded. Cancellation is cooperative and cannot establish
remote termination or rollback of a write already sent. Stop intake, join
outstanding FAQ requests and await `aclose()` before retiring dependencies.
The host owns session and provider lifecycles.

Count one final Report per logical request. Use its `eligible` property and
decision separately from its final outcome.

| Field | Interpretation |
| --- | --- |
| Decision | Bypass for ineligible input, incomplete before resolution, exact or semantic for accepted reuse, miss when eligible lookup finds no usable answer. |
| Outcome | Logical success, rejection, timeout, cancellation, overload or failure. A miss can still produce a successful generated answer. |
| Rejections | Invalid exact result and number of above-threshold semantic contenders vetoed together. Below-threshold rows are ordinary misses. Malformed storage responses can set the storage failure flag. |
| Avoided generation | True only on a validated hit when generation on a miss was authorized. Read-only hits do not claim avoided work. |
| Timing | Monotonic request elapsed time includes cache lookup, validation, actual model operations and attempted storage. Lookup seconds sum the reads. The nested embedding request gives embedding overhead. These are overlapping parts of the total. |
| Provider records | Optional real gateway request and attempt records for embedding and generation only. A successful provider call can still fail public validation. |

Keep the answer separate from reports. Reports contain no questions, answers,
vectors, domain identifiers or raw errors. There is no telemetry collector,
price calculation, billing reconciliation or savings estimate.

## Offline verification

Use the retained compatible environment in the repository root.

```sh
export SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0
export SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0
export SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0
export PYTHON_DOTENV_DISABLED=1
python -m pytest -q tests/unit/test_public_cache*.py tests/unit/test_model_gateway.py tests/unit/test_model_gateway_execution.py --tb=short -ra
ruff check app/backend/public_cache tests/unit/test_public_cache*.py
ruff format --check app/backend/public_cache tests/unit/test_public_cache*.py
```

[Workflow tests](../tests/unit/test_public_cache.py) use synthetic fixtures,
controlled clocks and scripted providers. [Storage tests](../tests/unit/test_public_cache_postgres.py)
compile PostgreSQL SQL and intercept session calls. They cannot establish
server-side constraint enforcement, driver behavior, concurrency, query plans
or cleanup on a database. Require separate owner approval for disposable
database checks and again for controlled model or workload measurements.
