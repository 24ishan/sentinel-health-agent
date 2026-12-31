# One traced alert with LAN Ollama

**Verified once with owner approval.** Each new run requires fresh approval
separate from the [scripted
rehearsal](operations.md#visual-gate). Never point the application worker at
this server or run the ordinary API alongside it. Use a trusted single-user
developer machine and the owner's own Ollama PC. No Kafka, Compose, application
DSN, retained data, downloads or telemetry exporters are required.

## Verified result

The owner reported the following results for one disposable synthetic run.
The owner screenshot confirmed the **execution timeline**. No other manual
browser checks are recorded as passed for this run.

| Observation | Result |
| --- | --- |
| Pinned model catalogs | Both verified, before and after execution |
| Model POST requests | 3, consisting of batch embedding, query embedding and generation |
| Retrieved documents | 2 |
| Enrichment | 1 completed attempt |
| Retrieval elapsed | 176.575 ms |
| Generation elapsed | 20,160.444 ms |
| Source event to saved enrichment | 20.380750 seconds |
| Final pytest result | 1 passed in 716.40s |
| Shutdown | Graceful API shutdown and disposable cleanup verified |

The event-to-save interval uses wall-clock timestamps. The stage durations
use monotonic clocks. Pytest elapsed time includes the interactive session.
This single observation establishes neither a latency baseline nor retrieval
or answer quality. The [normal application plan](operations-activation.md)
adds Kafka and the application's own retrieval client to the path.

## Owner preflight

1. On the **Ollama PC**, independently identify the current private LAN IPv4
   address of its active interface and the listening port owned by Ollama.
   Confirm the firewall allows only the trusted developer host as a remote
   client. Do not open a public listener, use a proxy, forward to a cloud
   model or change the server configuration for this check. If these
   conditions are missing, stop. Plain HTTP provides no peer authentication.
2. Form the exact origin `http://<LAN-IPv4>:<port>` using that information.
   Only canonical RFC 1918 IPv4 with an explicit non-default HTTP port is
   supported. No hostname, path, trailing slash, credentials or query.
   Never reuse a remembered address. Confirm both models are local and
   prevent pulls or tag changes during the run.
3. With permission for a **catalog GET only**, check both full SHA-256 values
   below directly on that PC. Use one of these alternatives. Check the
   address and process before entering the origin. Do not run a generation
   or embedding preflight.

Windows PowerShell on the model PC

```powershell
Get-NetIPAddress -AddressFamily IPv4 | Select-Object InterfaceAlias,IPAddress
Get-Process ollama | Select-Object Id,ProcessName
Get-NetTCPConnection -State Listen | Where-Object { $_.OwningProcess -in (Get-Process ollama).Id } | Select-Object LocalAddress,LocalPort,OwningProcess
$origin = Read-Host 'Confirmed LAN HTTP origin including port'
$catalog = curl.exe -q --noproxy "*" --connect-timeout 3 --max-time 5 --fail --silent --show-error "$origin/api/tags" | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Catalog unavailable' }
$catalog.models | Where-Object { $_.name -in 'nomic-embed-text:latest','llama3.2:latest' } | Format-List name,model,digest
```

Linux on the model PC

```sh
ip -br -4 addr
ss -ltnp | grep -i ollama
printf 'Confirmed LAN HTTP origin including port > '
IFS= read -r origin
curl -q --noproxy '*' --connect-timeout 3 --max-time 5 --fail --silent --show-error "$origin/api/tags" |
  python3 -c 'import sys,json
for m in json.load(sys.stdin)["models"]:
    if m["name"] in ("nomic-embed-text:latest","llama3.2:latest"):
        print(m["name"],m["model"],m["digest"])'
unset origin
```

Require exactly one entry each with matching `name` and `model`. Short IDs
from `ollama list` are insufficient.

| Tag | Required digest |
| --- | --- |
| `nomic-embed-text:latest` | `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f` |
| `llama3.2:latest` | `a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72` |

On the **developer machine**, check the local Linux daemon, retained image
and both free TCP ports. Stop on any failure or existing listener. Do not
pull an image, stop another service or use a remote daemon.

```sh
# Start in the Sentinel Health Agent repository root.
test -x ../.sentinel-phase12-venv/bin/python
test -S /var/run/docker.sock
env -i PATH="$PATH" HOME="$HOME" docker --host unix:///var/run/docker.sock info --format '{{.OSType}}'
env -i PATH="$PATH" HOME="$HOME" docker --host unix:///var/run/docker.sock image inspect --format '{{.Id}}' pgvector/pgvector:pg17
ss -Hltn 'sport = :8000 or sport = :8501'
```

**Stop for explicit owner approval** of the exact origin and both pins,
one fresh tmpfs PostgreSQL 17 container including pgvector and migration 007,
two additional catalog GETs, up to three model POSTs, temporary loopback
listeners and disposal of that container. Share no credentials. A mismatch,
uncertainty, timeout or interrupted run requires investigation and fresh
approval before any new invocation.

## Terminal 1 after approval

Use the same developer shell, a real interactive TTY and the existing Python
3.11 environment. Enter the approved origin at both prompts. Never use a
saved environment file. Execute this single node once.

```sh
unset APPROVED_ORIGIN
printf 'Approved LAN HTTP origin including port > '
IFS= read -r APPROVED_ORIGIN
env -i PATH="$PATH" HOME="$HOME" DOCKER_HOST=unix:///var/run/docker.sock \
  PYTHON_DOTENV_DISABLED=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  SENTINEL_TEST_PG17=1 SENTINEL_ATTEMPT_MODE=ollama-once \
  SENTINEL_ATTEMPT_ORIGIN="${APPROVED_ORIGIN:?explicit approval required}" \
  SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
  SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 \
  SENTINEL_RETRIEVAL_EVALUATION=0 SENTINEL_ANSWER_EVALUATION=0 \
  LANGSMITH_TRACING=false LANGSMITH_TRACING_V2=false LANGCHAIN_TRACING=false \
  LANGCHAIN_TRACING_V2=false LANGFUSE_TRACING_ENABLED=false OTEL_SDK_DISABLED=true \
  DO_NOT_TRACK=1 RAGAS_DO_NOT_TRACK=true STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
  ../.sentinel-phase12-venv/bin/python -B -m pytest -p no:cacheprovider -q -s -rs --tb=no \
  tests/integration/ollama_attempt_probe.py::test_ollama_attempt
```

Note the generated `alert-test-…` container name for the cleanup check.
At the hidden prompt enter a fresh high-entropy Operations phrase of 24–128
printable ASCII characters with no outer spaces. Keep it out of shell
arguments, screenshots and browser storage. The fixture starts before the
second origin confirmation. No model request precedes that confirmation.

Wait for **Verified two pinned catalogs, three POSTs, two chunks and one
completed attempt.** Also require successful Uvicorn binding on
`127.0.0.1:8000` in this terminal. On a skip, bind failure or missing
confirmation, stop and check cleanup. Never send a phrase to an unknown
listener. The Operations-only API requests shutdown after ten minutes.

## Terminal 2 and browser

```sh
# Start in the Sentinel Health Agent repository root.
env -i PATH="$PATH" HOME="$HOME" PYTHON_DOTENV_DISABLED=1 \
  SENTINEL_OPERATIONS=1 SENTINEL_BACKEND_URL=http://127.0.0.1:8000 \
  STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
  ../.sentinel-phase12-venv/bin/python -B -m streamlit run app/dashboard/home.py \
  --server.address 127.0.0.1 --server.port 8501 --server.headless true
```

1. Open [Streamlit](http://127.0.0.1:8501) on the developer host. Choose
   **Operations → Overview**, enter the temporary phrase and select **Read
   snapshot**. Expect one alert, one completed, one attempt, zero waiting or
   retrying and zero ingestion rejections. Skip clinical pages.
2. Choose **Alert explorer**, page 1. Re-enter the phrase and select **Read
   tracked alerts**. Require the **Observed LAN Ollama** banner and exactly
   one alert. Expand it. Record the actual claim and finish times, attempt 1
   COMPLETED, context OK, retrieval OK with two documents, LLM generation OK,
   both elapsed values and no scheduled retry. Do not record the phrase or
   any clinical content.
3. Submit a different well-formed phrase. Expect denial and no previous rows.
   Decline credential saving. A pytest pass alone cannot verify the browser.

## Shutdown and cleanup

Close the tab and stop Streamlit with Ctrl+C in terminal 2. Leave terminal 1
open until its timer expires, pytest exits and the fixture prints
`Disposable container and tmpfs cleanup verified`. An early interrupt may
prevent confirmation. In terminal 1 use the exact name recorded above.

```sh
unset APPROVED_ORIGIN
printf 'Exact generated alert-test container name > '
IFS= read -r OWNED_NAME
env -i PATH="$PATH" HOME="$HOME" docker --host unix:///var/run/docker.sock ps -a \
  --filter "name=^/${OWNED_NAME:?name required}$" --format '{{.Names}}'
ss -Hltn 'sport = :8000 or sport = :8501'
unset OWNED_NAME
```

Require both checks to succeed with empty output. Discard the phrase.
If cleanup is uncertain, stop and reconcile the recorded name, fixture label
and container ID before any separately approved intervention. Never prune
resources, remove images or stop the owner's Ollama server. A client timeout
cannot guarantee that remote work stopped.

**Future temporary UIs.** Prefer a deliberate stop in the owning terminal
after visual inspection. Have the host request graceful Uvicorn exit, await
shutdown and fixture cleanup, then report the result. Keep a maximum lifetime
only as a safety fallback. The current pytest host still uses the timer.

## Scope and measurement boundaries

The [probe](../tests/integration/ollama_attempt_probe.py) uses the existing
[isolated fixture](../tests/integration/test_alert_migration.py) with a random
database, role, password, loopback port and tmpfs. It checks database and user,
creates the fresh ORM schema, vector extension and synthetic guideline table,
then applies 007 there only. No application database settings are loaded.
The [one-shot adapter](../tests/ollama_attempt.py) calls the actual ingestion
function, traced store, worker processing slot and patient-aware prompt
builder. It substitutes a bounded HTTP and pgvector backend for the normal
RAG client. No polling loop, gateway retries or second claim. One synthetic
patient and one abnormal event are the only input case.

| In order | Successful execution | Deadline |
| --- | --- | --- |
| GET /api/tags | Both pins checked before sending synthetic text | 5 s |
| POST /api/embed | Two synthetic guideline chunks in one batch, 768 dimensions each | 30 s |
| POST /api/embed | One fixed synthetic query, then pgvector cosine ordering with ordinal tie break | 30 s for HTTP |
| POST /api/generate | Exact synthetic prompt, non-streaming, 128 predicted tokens maximum, normal stop required | 60 s |
| GET /api/tags | Confirm both pins again | 5 s |

The transport consumes each slot before dispatch, checks the exact origin,
method, body and allowed headers, caps responses at 256 KiB and forbids
redirects, ambient proxies, cookies and authentication. There is no warm-up,
fallback or automatic retry. The worker has a 110-second enrichment budget
and 180-second lease. An outer 200-second cooperative deadline covers schema
preparation through reconciliation, excluding container allocation, operator
input and visual inspection. The final catalog check detects changed pins
at that point. It cannot prove server identity or rule out a transient tag
swap. The client closes before any UI reads.

The explorer reads committed measurements. Retrieval covers query embedding,
network, SQL and document handling. Generation includes the Ollama round trip
and response handling. Document seeding and catalog checks are outside both.
Context elapsed time, pure device latency, retrieval relevance and answer
quality are **unobserved**. Two returned documents out of two available
establishes execution only. No performance baseline or clinical assessment
follows from this case.

## Offline verification

Use the [offline environment](../README.md#ci-and-local-verification) with
both attempt variables unset, all integration gates disabled and no secrets.

```sh
unset SENTINEL_ATTEMPT_MODE SENTINEL_ATTEMPT_ORIGIN
../.sentinel-phase12-venv/bin/python -B -m pytest -p no:cacheprovider -q \
  tests/unit/test_ollama_attempt.py tests/unit/test_alert_explorer.py \
  tests/unit/test_operations.py tests/unit/test_attempts.py
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 SENTINEL_TEST_PG17=0 \
  ../.sentinel-phase12-venv/bin/python -B -m pytest -p no:cacheprovider -q -rs --setup-show \
  tests/integration/ollama_attempt_probe.py::test_ollama_attempt
```

Require the dedicated probe to skip before setup. The unit suite uses mock
HTTP responses and database doubles. It cannot establish remote compatibility,
actual timings or live PostgreSQL integration.
