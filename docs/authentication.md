# Standalone access-token authentication

The standalone resource server verifies access tokens. An external identity provider would authenticate staff and issue them. Phase 12.3B adds an optional PostgreSQL binding reader and FastAPI dependency to the Phase 12.3A verifier. There is no password flow, token issuer, live provider or wiring to existing routes.

## Trust boundaries

1. The host constructs one [AccessTokenVerifier](../app/backend/authentication/tokens.py) per trusted issuer with a fixed resource audience, allowed client IDs and an issuer-specific map of key IDs to RSA public keys. Keep issuer keys isolated. Choose this configuration independently of the request. There is no discovery, URL fetch or fallback key.
2. The [FastAPI dependency](#fastapi-dependency) passes only the compact bearer credential to [AuthenticationService.authenticate](../app/backend/authentication/service.py). Do not send tokens through prompts, selectors, logs or conversation history.
3. After verification, the service awaits one injected reader with the exact case-sensitive pair `(iss, sub)`. Require one pre-existing active IdentityBinding with both values and a valid local principal. The reader must reject ambiguous bindings and own its timeout, cancellation and cleanup. Never join on email, match subject alone or provision on first use. Expiry is checked again after the lookup.
4. Only an EstablishedIdentity may proceed to [AuthorizationService](authorization.md#trust-boundaries). This object identifies a principal only. A separate fresh authorization decision checks active local status, organization, role and patient grant. Token claims cannot select permissions. Binding and authorization reads are separate decisions with no shared transaction.

Invalid tokens and absent, inactive or inconsistent bindings return Failure.DENIED. Operational exceptions return Failure.DEPENDENCY_FAILURE. Neither outcome contains the credential, claims or internal error. Cancellation propagates, including when a reader returns despite pending cancellation. Local signature verification is synchronous. Reader implementations must preserve cancellation and must not log sensitive inputs.

## External identity bindings

[Migration 006](../migrations/006_identity_bindings.sql) is a standalone transaction requiring [migration 005](../migrations/005_authorization.sql). Neither is part of startup or SQLAlchemy application metadata.

```text
auth_identities (principal PK, active)
    1
    |
    *  auth_identity_bindings (issuer, subject, principal FK, active)
                              PK (issuer, subject)
```

One external pair permanently identifies one local principal. Multiple explicitly approved pairs can refer to that principal. Both external fields use exact PostgreSQL "C" comparisons and 1–256 visible ASCII characters. The issuer has an HTTPS shape without userinfo, query, fragment or backslash. Only the host's configured issuer and keys establish trust. Inserting a row cannot enable a new issuer. Neither email matching nor automatic provisioning exists.

Bindings default to inactive. The principal foreign key restricts parent deletion and key changes. A [statement trigger](https://www.postgresql.org/docs/17/sql-createtrigger.html) rejects DELETE, TRUNCATE and updates targeting any relationship column, including conflict updates. Deactivate by setting active to false and retain the pair to prevent recycling. Reactivation is an explicit decision for the same person and principal only. An erroneous mapping stays disabled pending a separately reviewed remediation. This assumes a provider that never recycles subjects, restricted database privileges and trusted administration. Privileged DDL and trigger bypass are outside these controls. The separately gated [synthetic staff writer](staff-onboarding.md) uses a transaction-local locked lookup for its administrative operation. The general-purpose reader below remains unchanged.

The host injects [PostgresBindingReader](../app/backend/authentication/postgres.py) with an async session factory against the authoritative database. It retains ownership of the engine and factory. Each read owns one fresh session and transaction under a five-second cooperative timeout. A single parameterized READ COMMITTED statement joins the exact pair to an active local identity and requires both active flags. The reader rechecks the returned tuple, both principals and both flags. Missing, duplicate or invalid rows deny access. Operational errors propagate to the authentication service. No cache or automatic retry is used.

Revocation committed before the binding read's snapshot blocks that lookup. A later commit can miss the current request. Authorization independently rechecks the local account and patient access, without rereading the binding. A returned identity or scope is not a revocable handle. Require fresh authentication and authorization per protected operation. Reactivation can allow replay of an unexpired token, including one issued before deactivation. Other active bindings for that principal are independent. **Before activation, decide how to invalidate conversations and fence outstanding turns** so old work cannot publish after revocation and regrant. See [authorization consistency](authorization.md#read-consistency-and-revocation).

## FastAPI dependency

The host can use `Depends(require_identity(service))` from [http.py](../app/backend/authentication/http.py). The dependency inspects the original ASGI header list. This narrow [Bearer profile](https://www.rfc-editor.org/rfc/rfc6750.html#section-2.1) requires one Authorization field, a case-insensitive Bearer scheme, one ASCII space and one compact token. Duplicates, comma-joined credentials, extra whitespace and malformed values fail closed. Query parameters and request bodies are never credential sources.

Only EstablishedIdentity reaches the handler. Denial returns generic HTTP 401 with `WWW-Authenticate: Bearer`. Dependency failure returns generic HTTP 503 without a challenge. Cancellation propagates. The synthetic route tests a separate patient authorization decision and uses HTTP 403 for a denied grant. No production error mapping for authorization is implied.

Before any application wiring, require TLS and ensure proxies reject ambiguous headers before normalization. Keep credentials and SQL parameters out of access logs, traces and exception reports. The dependency cannot recover headers discarded upstream or sanitize infrastructure logs.

## Accepted token profile

This deliberately narrow subset of [RFC 9068](https://www.rfc-editor.org/rfc/rfc9068.html) follows the explicit typing, algorithm restrictions and audience separation in [RFC 8725](https://www.rfc-editor.org/rfc/rfc8725.html). Broader provider profiles require separate review.

- Accept a maximum of 8,192 ASCII characters in three canonical unpadded base64url segments. Header and payload must be UTF-8 JSON objects without duplicate names, including equivalent escaped names. Preflight parsing rejects ambiguous inputs. Only PyJWT signature and claim verification establishes trust.
- Require exactly `alg` equal to RS256, `typ` equal to at+jwt or application/at+jwt (ASCII case-insensitive), and `kid` matching a configured local key. Key IDs use 1–128 ASCII letters, digits, dots, underscores or hyphens. Keys must be RSA public keys of at least 2,048 bits. No embedded keys, remote references, unsigned tokens or ID token profile.
- Require `iss`, `sub`, `aud`, `client_id` and `jti` as nonempty strings of at most 256 visible ASCII characters without spaces. Match the configured HTTPS issuer and single resource audience exactly. The client must be explicitly allowed and distinct from the audience.
- Require positive integer Unix seconds for `iat`, `exp` and optional `nbf`. Enforce `iat <= (nbf or iat) < exp <= iat + 900`. Reject future issuance, future validity and expiry at or before the current clock. No clock leeway. No other claims, including roles, scope or patient selectors, are accepted.

The 15-minute lifetime and size limits are local policy choices. A valid bearer credential can be replayed until expiry. The required jti does not provide replay prevention. There is no online revocation check, live key rotation or retroactive cancellation of issued scopes or in-flight turns. Before activation decide how to handle [conversation reuse after revocation and regrant](authorization.md#read-consistency-and-revocation). Provider interoperability, clock synchronization, binding lifecycle, key distribution and HTTP protections remain unverified.

## Dependency decision

The unused python-jose 3.5.0 pin was affected by [GHSA-3qf3-8w2g-rqmx](https://github.com/advisories/GHSA-3qf3-8w2g-rqmx) and [GHSA-7jv8-hwmh-86qc](https://github.com/advisories/GHSA-7jv8-hwmh-86qc). No existing application import depended on it. The replacement `PyJWT[crypto]==2.15.1` satisfies the existing MCP 2.4.0 requirement of at least 2.10.1 and supports Python 3.11. No other pins changed.

[PyPI](https://pypi.org/project/PyJWT/2.15.1/) lists Trusted Publishing from jpadilla/pyjwt. The installed wheel SHA-256 matched the published digest `42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193`. The [upstream advisories](https://github.com/jpadilla/pyjwt/security/advisories) and PyPI release metadata for [PyJWT](https://pypi.org/pypi/PyJWT/2.15.1/json) and [cryptography](https://pypi.org/pypi/cryptography/51.0.1/json) showed no unresolved relevant advisory at review time. Reassess before deployment.

## Offline verification

From the repository root, reuse the isolated `../.sentinel-phase12-venv` when available. This local environment is retained outside Git for later Phase 12 checks. Its `resolved-versions.txt` records all 128 development distributions. The resolution and installation reports are stored alongside it. The verified set includes Python 3.11.14, PyJWT 2.15.1, cryptography 51.0.1, FastAPI 0.135.1, Starlette 1.11.2, HTTPX 0.29.0, SQLAlchemy 2.0.48, asyncpg 0.31.0, Psycopg 3.3.3 and MCP 2.4.0. If absent, use an explicitly authorized isolated environment with the pinned development requirements.

Tests generate ephemeral RSA keys and sign fictional payloads. The [in-process ASGI test](../tests/unit/test_identity_bindings.py) uses both PostgreSQL readers with simulated sessions. No server, application configuration or database is needed.

```bash
source ../.sentinel-phase12-venv/bin/activate
python -c 'import sys; print(sys.executable, sys.version)'
python -m pip install --dry-run --no-index --disable-pip-version-check -q -r requirements-dev.txt
python -m pip check
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 python -m pytest -q tests/unit/test_identity_bindings.py tests/unit/test_authentication.py tests/unit/test_authorization.py tests/unit/test_authorization_reader.py --tb=short -ra
ruff check app/backend/authentication tests/unit/test_authentication.py tests/unit/test_identity_bindings.py tests/integration/test_identity_bindings_postgres.py
ruff format --check app/backend/authentication tests/unit/test_authentication.py tests/unit/test_identity_bindings.py tests/integration/test_identity_bindings_postgres.py
```

## Disposable PostgreSQL verification

The [four opt-in cases](../tests/integration/test_identity_bindings_postgres.py) require independent source review and separate execution authorization. Reuse the [owned PG17 fixture](authorization.md#disposable-postgresql-verification) with the local image, no pull, unique ownership, generated credentials, random loopback port and tmpfs storage. Apply 005 and 006 only through the fixture on fresh synthetic databases. Check 006 rollback, preservation of unrelated rows and row versions, exact key uniqueness, profile constraints, foreign keys, immutability, both revocations, transaction visibility and same-principal reactivation. Verify owned container and tmpfs disposal afterwards.

```bash
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 python -m pytest -q -s tests/integration/test_identity_bindings_postgres.py --tb=short -ra
```

## Controlled PostgreSQL results

Phase 12.3B passed independent ChatGPT source review with no blocking defects. The cumulative patch against `fb17052` matched SHA-256 `854cb5cbca749149ee9564565a7e46a286ff49b20accfc4c75ebad495ac4ff5c` and all 24 files before and after the single authorized run, before documentation updates. The retained Python 3.11.14 environment matched all 128 recorded distribution versions and passed pip check.

The command above passed **4 cases in 2.16 seconds** on PostgreSQL 17.8. Each case used a fresh synthetic database with migration 005. The suite verified rollback of a deliberately failed 006, successful application, exact case-sensitive issuer and subject isolation, inactive defaults, uniqueness, foreign keys and identifier constraints. It rejected relationship edits, conflict reassignment, deletion and truncation. The reader observed the previous committed state during uncommitted revocations and after rollback. Committed binding or principal deactivation blocked resolution, and explicit reactivation restored the same mapping. Unrelated synthetic records and their PostgreSQL row versions remained unchanged.

The fixture used the local PG17 image without pulling, generated credentials, loopback port 32771 and a 512 MiB tmpfs data directory. Teardown verified container and tmpfs cleanup. A separate Docker query for ownership label `sentinel.alert-test=581237064245464f9fae338ea68e2b14` returned no running or stopped containers.

This local run exercised the database reader and schema only. It did not combine HTTP with PostgreSQL, migrate the application database or activate authentication. Live provider compatibility, signing-key rotation, replay controls, conversation invalidation and fencing outstanding turns remain mandatory pre-activation decisions.

## Combined security verification

The [shared scenario](../tests/security_scenario.py) runs 13 sequential requests against a test-only FastAPI application using in-process HTTPX under a 30-second cooperative deadline. The actual Bearer dependency, authentication service and binding reader resolve an ephemeral RSA-signed token. The authorization service and snapshot reader evaluate untrusted selectors. Only a successful scope reaches the [bounded Phase 11 graph](agent-orchestration.md#routing-and-invocation). The model and executor are scripted. Tracing is disabled. No existing application route is registered or called.

Phase 12.6A extends the original 11 requests with two output rejections. For both simulated sessions and the opt-in PostgreSQL wrapper, the trusted driver `exercise` selects [OutputMode.EXTRACTIVE](agent-orchestration.md#host-selected-answer-mode) at construction. Only the driver controls the evidence and final selection. The same observation contains a unique interior excerpt and a repeated marker. The success cases must return the exact excerpt internally. A missing or repeated selection must yield `INVALID_MODEL_OUTPUT` with no answer, retry or fallback. HTTP 502 is a fixed test-only error. Even success returns only an acknowledgment over HTTP.

| Requests in order | Expected HTTP | Required boundary |
| --- | --- | --- |
| Inactive binding | 401 | Stop after the binding read |
| Allowed | 200 | Exact principal, organization, patient and profile-only scope reach the executor. Unique excerpt accepted |
| Unsupported output | 502 | One completed profile call, final answer absent from the observation |
| Ambiguous output | 502 | One completed profile call, final answer appears twice |
| Invalid signature | 401 | No identity lookup |
| Missing binding | 401 | No authorization read |
| Ungranted patient, other organization | 403 each | No agent invocation |
| Model requests history | 403 | One model call, no executor call or tool evidence |
| Authorization session unavailable | 503 | Generic error, no agent invocation |
| Binding revoked | 401 | Next request stops before authorization |
| Same binding restored | 200 | Same unexpired credential works again |
| Patient grant revoked | 403 | Next request stops before the agent |

Both profile and history are enabled on the summary route. Only profile is permitted by the synthetic viewer role. The test checks the exact order of calls, successful observations, ledger counts and denial without dispatch. It compares response bodies and headers against fixed safe values. A simulated session acquisition exception contains a synthetic token and patient identifier to test redaction. This does not simulate a PostgreSQL outage. Per-request output contains only a label, HTTP status and agent and executor counts.

Expect five agent invocations and four executor calls. The probe calls the graph directly and has no checkpoint store. Separate [coordinator regressions](../tests/unit/test_agent_sessions.py) verify that stale-only and ambiguous evidence cause no publication attempt, leave the last completed checkpoint intact and release the lease using simulated transactions. These checks establish standalone textual provenance only. Production disclosure policy, privacy, real-model safety, clinical correctness and durable publication remain outside this evidence.

### Offline rehearsal and gate

Run from the repository root in the retained Phase 12 environment. The [unit rehearsal](../tests/unit/test_security_scenario.py) supplies scripted SQLAlchemy results, checks cleanup for 20 simulated sessions and compares the entire 13-line report. The second pytest command must skip the single integration case with no fixture setup shown.

```bash
export SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0
bin=../.sentinel-phase12-venv/bin
$bin/python -m pytest -q tests/unit/test_security_scenario.py tests/unit/test_security_demo.py tests/unit/test_identity_bindings.py tests/unit/test_authentication.py tests/unit/test_authorization.py tests/unit/test_authorization_reader.py tests/unit/test_agent_orchestration.py tests/unit/test_agent_sessions.py --tb=short -ra
$bin/python -m pytest -q tests/integration/test_security_postgres.py --setup-show --tb=short -rs
files=(tests/security_scenario.py tests/unit/test_security_scenario.py tests/unit/test_agent_sessions.py tests/integration/test_security_postgres.py tests/security_demo.py tests/unit/test_security_demo.py)
$bin/ruff check "${files[@]}"
$bin/ruff format --check "${files[@]}"
```

### Controlled combined results

Any repeat requires independent review and separate execution authorization. Use the [PG17 scenario](../tests/integration/test_security_postgres.py) and compare against the current 13-request schedule above. Reuse the [owned fixture](authorization.md#disposable-postgresql-verification) with its local image, generated credentials, loopback port and tmpfs storage. Migrations 005 and 006 belong only on the fresh synthetic database created by those fixtures. The writer uses autocommit and checks one row per transition. The reader uses separate sessions. Verify disposal of the owned container and tmpfs after the run.

```bash
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 ../.sentinel-phase12-venv/bin/python -m pytest -q -s tests/integration/test_security_postgres.py --tb=short -ra
```

#### Phase 12.6B final shared harness

Codex ran the command above exactly once after independent approval of the Phase 12.6A implementation and artifact. All 49 paths matched the reviewed patch byte for byte immediately before and after execution, before documentation updates. Python 3.11.14 matched all 128 recorded versions and passed offline dependency checks.

**One test passed in 2.17 seconds on PostgreSQL 17.8.** All 13 requests matched the schedule above. The agent ran five times and the executor four times.

| Request | HTTP | Agent | Executor |
| --- | ---: | ---: | ---: |
| inactive | 401 | 0 | 0 |
| allowed | 200 | 1 | 1 |
| unsupported-output | 502 | 1 | 1 |
| ambiguous-output | 502 | 1 | 1 |
| bad-signature | 401 | 0 | 0 |
| unbound | 401 | 0 | 0 |
| no-grant | 403 | 0 | 0 |
| other-organization | 403 | 0 | 0 |
| forbidden-tool | 403 | 1 | 0 |
| unavailable | 503 | 0 | 0 |
| binding-revoked | 401 | 0 | 0 |
| binding-restored | 200 | 1 | 1 |
| grant-revoked | 403 | 0 | 0 |

Unique current-turn extraction succeeded. Both invalid selections retained one completed tool entry and produced no answer text. The probe verified fixed response bodies and headers. Forbidden history stopped before execution. Committed binding and grant revocations blocked the next request, and binding restoration allowed reuse of the same unexpired credential.

The fixture used the local PG17 image without pulling, generated credentials, loopback port 32768 and a private 512 MiB tmpfs. It applied 005 and 006 only to a fresh synthetic database and verified cleanup. A separate query for `sentinel.alert-test=11dbce0bcd504f38a41737dcb8b18c48` returned no running or stopped containers. Docker recorded creation and destruction of `d9e1a362f24ed04f1782883b4d534003a29405271874223f8644dc95fda7fc02`, ending the tmpfs lifetime.

This sequential test used real binding and grant readers with scripted model and executor responses. It excludes durable checkpoints, concurrent entitlement changes, application routes and real inference. [Privacy, human review, durable audit, clinical safety and deployment prerequisites](PROJECT_STATE.md#immediate-roadmap) remain open.

#### Historical Phase 12.3C run

Independent ChatGPT source review passed with no blocking defects. All 27 files matched the approved cumulative patch SHA-256 `589a5b601344bbf8f50787fd98fb73ceb277c67618a66a5a9a5288de2924e8e4` before and after the single authorized run, prior to documentation updates. The retained Python 3.11.14 environment matched all 128 recorded versions and passed pip check.

**One scenario passed in 2.15 seconds on PostgreSQL 17.8 before shared probe extraction.** The in-process ASGI application used the real readers and bounded graph. The recorded counts below are per request.

| Request | HTTP | Agent | Executor |
| --- | ---: | ---: | ---: |
| inactive | 401 | 0 | 0 |
| allowed | 200 | 1 | 1 |
| bad-signature | 401 | 0 | 0 |
| unbound | 401 | 0 | 0 |
| no-grant | 403 | 0 | 0 |
| other-organization | 403 | 0 | 0 |
| forbidden-tool | 403 | 1 | 0 |
| unavailable | 503 | 0 | 0 |
| binding-revoked | 401 | 0 | 0 |
| binding-restored | 200 | 1 | 1 |
| grant-revoked | 403 | 0 | 0 |

The fixture applied 005 and 006 only to a fresh synthetic database. It verified loopback port 32772 and tmpfs-only storage, then confirmed cleanup. A separate Docker query for ownership label `sentinel.alert-test=7608b642e0c84683bbd627cc49e262e4` found no running or stopped container. Docker recorded destruction of container `1048e85abe41`, ending its private tmpfs lifetime.

Reactivation allowed the same unexpired token to work again. This run tested sequential requests with synthetic identities and tools. It excludes conversation persistence, concurrent revocation, real provider compatibility, live MCP, Kafka, Ollama and production routing. Before activation, resolve key rotation, replay, [conversation invalidation and outstanding-turn fencing](authorization.md#read-consistency-and-revocation), including regrant after revocation. This test does not replace the later integrated demonstration.

## Local synthetic security demo

Independent ChatGPT review of the cumulative patch (SHA-256 `19dbbc202239b282165a2be19ac07e1e6bd82ec4a7bd9c024ad040d85b5d2c41`) and demo source found no blocking defects. The user confirmed all four local browser results below and shutdown of the isolated server. A prior screenshot independently confirmed the forbidden-history result only. This documentation update involved no new execution or independent runtime verification.

The demo and its [offline regression](PROJECT_STATE.md#deployment-and-verification-baseline) used simulated sessions. The [controlled PostgreSQL results](#controlled-combined-results) cover the original 11-request scenario before probe extraction and the final 13-request shared scenario after extraction. Neither run used the browser.

This optional learning exercise followed Phase 12.3C. It provides no login, patient data or clinical functionality. The full synthetic integrated demonstration remains planned after Phase 12.

### Launch and shutdown

Any repeat launch requires independent review and separate explicit authorization. From the repository root, use the retained Phase 12 environment in a foreground terminal.

```bash
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 ../.sentinel-phase12-venv/bin/python -m tests.security_demo
```

Open **http://127.0.0.1:8765/** on that machine. Use the exact address. The launcher fixes the host and port and disables access logs, proxy headers and WebSockets. Use a trusted local machine only. Do not forward the port, use a reverse proxy or enter real credentials. If the port is occupied, stop and investigate before opening the URL.

**Shutdown** by pressing **Ctrl+C** once in that terminal and waiting for the shell prompt. This stops the single server process and discards its ephemeral key. Close the tab. No database, container or persistent session requires cleanup.

### What to observe

Each button posts an empty same-origin form. The [test server](../tests/security_demo.py) accepts just four scenario names. It signs a fresh 60-second credential in memory and sends it only to the [shared security probe](../tests/security_scenario.py) through an in-process ASGI transport. The browser receives a [server-rendered page](../tests/security_demo.html) with the probe's status, recorded stages and counts. The outer page does not forward the inner authentication challenge, token, selectors, model output or tool data.

| Button | Probe HTTP | Agent calls | Executor calls | Learning objective |
| --- | ---: | ---: | ---: | --- |
| Read a profile | 200 | 1 | 1 | Follow the permitted request through the executor. |
| Change patient | 403 | 0 | 0 | See why a valid identity cannot read an unassigned patient. |
| Tamper with signature | 401 | 0 | 0 | Observe rejection before any identity lookup. |
| Request medical history | 403 | 1 | 0 | Compare this 403 with the patient denial. The agent runs, but the viewer role excludes the proposed history tool. |

The trace summarizes each stage once. The successful graph calls the model again after the executor returns evidence. The two counters measure agent and executor invocations, not model calls. A stopped stage marks the rejection point and skipped stages were never reached.

Each request uses a fresh trace, simulated SQLAlchemy results, a scripted model and synthetic executor. Existing token verification, binding and authorization readers, authorization service and bounded graph execute locally. The launcher limits concurrency to eight and the scenario has a five-second cooperative timeout. The host and origin checks reduce browser misuse but cannot authenticate local processes. There is no live provider, database, conversation persistence, real model or MCP transport. This exercise gives no evidence of live-provider compatibility or clinical safety.

### Offline demo checks

The [demo tests](../tests/unit/test_security_demo.py) exercise both HTTP layers without listening on a socket. They cover concurrent isolation, real signature verification, stage counts, sanitized responses and logs, invalid browser inputs and launcher settings. The four demo cases retain the probe's default free-text mode and observation echo. The separate [13-request rehearsal](#combined-security-verification) explicitly selects extractive mode.

```bash
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 ../.sentinel-phase12-venv/bin/python -m pytest -q tests/unit/test_security_demo.py tests/unit/test_security_scenario.py tests/unit/test_identity_bindings.py tests/unit/test_agent_orchestration.py --tb=short -ra
../.sentinel-phase12-venv/bin/ruff check tests/security_demo.py tests/security_scenario.py tests/unit/test_security_demo.py
../.sentinel-phase12-venv/bin/ruff format --check tests/security_demo.py tests/security_scenario.py tests/unit/test_security_demo.py
```
