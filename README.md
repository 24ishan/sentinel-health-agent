# 🏥 Sentinel Health Agent

An AI-powered, real-time clinical alert monitoring system. Consumes patient vitals from Apache Kafka, enriches alerts with **Retrieval-Augmented Generation (RAG)** using local LLMs via Ollama, onboards patients with full medical history, and provides nurses with a **LangGraph chatbot with structured tool calling** for clinical consultation.

> Synthetic-data prototype. A completed enrichment means the worker saved structurally valid text. It does not establish clinical accuracy or usefulness.

---

## Developer guide

- [Isolated Compose demo and controlled execution prerequisites](docs/compose-demo.md)
- [Operations workspace and local access](docs/operations.md)
- [Project state and immediate roadmap](docs/PROJECT_STATE.md)
- [Integrated backend demonstration and local report viewer](docs/integrated-backend-demo.md#local-report-viewer)
- [Engineering instructions](AGENTS.md)
- [Alert persistence, migrations and delivery guarantees](docs/alert-persistence-foundation.md)
- [Regression commands and opt-in integration tests](docs/alert-persistence-foundation.md#phase-91c-verification)

### Repository Codex skills

**Verified in PyCharm — explicit file-based execution.** Ask Codex to read and follow the skill file using its path from the repository root. Use one prompt per task.

```text
Read and follow .agents/skills/sentinel-review/SKILL.md. Review the staged diff for regressions and missing tests.
Read and follow .agents/skills/sentinel-verify/SKILL.md. Verify the current changes.
Read and follow .agents/skills/sentinel-prepare-pr/SKILL.md. Prepare a checkpoint and a PR draft against main.
```

**Optional native invocation.** Codex interfaces that discover these skills can use the prompts below. The current PyCharm integration does not discover them, so native invocation remains unverified there.

```text
$sentinel-review Review the staged diff for regressions and missing tests.
$sentinel-verify Check the current changes using focused local tests.
$sentinel-prepare-pr Prepare a checkpoint and a PR draft against main.
```

[Review](.agents/skills/sentinel-review/SKILL.md) is read-only.
[Verification](.agents/skills/sentinel-verify/SKILL.md) requires separate approval for disposable integration tests.
[Preparation](.agents/skills/sentinel-prepare-pr/SKILL.md) checks documentation against the changes and verification evidence. It supports checkpoint-only and PR-only requests and reports gaps without editing, staging or publishing anything.

### CI and local verification

The [CI workflow](.github/workflows/ci.yml) defines two checks for pull requests targeting `main` (including drafts) and pushes to `main`. **Ruff** checks lint and formatting. **Unit tests** validates both demo Compose profiles statically, checks dependencies and runs only `tests/unit`. Neither job requires application credentials or running services.

To reproduce both checks from the repository root in a fresh Python 3.11 environment, run the following commands. The development requirements include Ruff. The static check requires the Docker CLI and Compose v2. It renders synthetic configuration with an unreachable daemon socket.

```sh
python deploy/check_compose.py
python -m pip install -r requirements-dev.txt
python -m pip check
ruff check .
ruff format --check .
env -u OLLAMA_API_KEY -u OLLAMA_HOST -u SENTINEL_PROBE_ENDPOINT \
  -u LANGSMITH_API_KEY -u LANGCHAIN_API_KEY -u LANGSMITH_ENDPOINT -u LANGCHAIN_ENDPOINT \
  LANGSMITH_TRACING_V2=false LANGFUSE_TRACING_ENABLED=false RAGAS_DO_NOT_TRACK=true DO_NOT_TRACK=1 \
  STREAMLIT_BROWSER_GATHER_USAGE_STATS=false PYTHON_DOTENV_DISABLED=1 LANGSMITH_TRACING=false \
  LANGCHAIN_TRACING=false LANGCHAIN_TRACING_V2=false OTEL_SDK_DISABLED=true \
  SENTINEL_TEST_INTEGRATED_DEMO=0 SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 \
  SENTINEL_TEST_CACHE_PG=0 SENTINEL_TEST_CACHE_MODELS=0 SENTINEL_RETRIEVAL_EVALUATION=0 SENTINEL_ANSWER_EVALUATION=0 \
  python -m pytest -q tests/unit --tb=short -ra
```

## 🏗️ Architecture

The backend runs as three independent processes. FastAPI serves requests, the ingestion worker persists alerts and the enrichment worker generates advice. See [controlled local verification and shutdown](docs/alert-persistence-foundation.md#controlled-activation-e6) and [project state](docs/PROJECT_STATE.md) for deployment status and evidence limits.

```text
Simulator → Kafka → ingestion worker → PostgreSQL ← enrichment worker → pgvector + Ollama
                                          ↑
Streamlit → FastAPI (optional RAG) ────────┘
```

The [Operations workspace](docs/operations.md#phase-15-inspection) reads
persisted alert metadata through two optional, phrase-protected FastAPI
routes. With tracing enabled, the worker records claims and saves observed
stage details during lease-fenced finalization. Historical synthetic
benchmarks use recorded results independently of those routes.

## 🔄 Data Flow

### Durable alert pipeline

Ingestion validates each record without AI. Normal readings create no alert. Abnormal readings commit a pending alert before acknowledgment. Replaying the same event preserves the original row. Invalid payloads require durable rejection evidence before acknowledgment. See the [delivery contract](docs/alert-persistence-foundation.md#phase-91c-durable-kafka-delivery).

FastAPI serves persisted alerts through `GET /history` while advice is pending. The enrichment worker claims alerts independently and updates the same rows with advice or failure state.

### Standalone security boundaries

The [synthetic staff onboarding demo](docs/staff-onboarding.md) uses a separate
loopback form and bearer-protected API. An authenticated administrator can
create local viewer or monitor memberships for approved fictional subjects.
No external accounts or patient grants are created.

The [combined synthetic scenario](docs/authentication.md#combined-security-verification) connects JWT verification and identity bindings to patient authorization and the bounded agent. Existing API routes and the dashboard do not enforce these controls. The [activation prerequisites](docs/PROJECT_STATE.md#immediate-roadmap) remain open.

- The host supplies an authorized scope. The graph checks tool arguments and permissions before dispatch and validates message, history, observation and answer text. Optional [extractive output](docs/agent-orchestration.md#host-selected-answer-mode) requires a unique current-turn excerpt. It cannot establish truth, clinical safety or appropriate disclosure.
- [Turn audit metadata](docs/agent-orchestration.md#standalone-turn-audit-metadata) contains in-memory status and counts with a host-generated correlation ID. There is no durable security audit sink.
- The [synthetic advice gate](docs/alert-persistence-foundation.md#standalone-synthetic-advice-review) controls release on one event loop. The existing enrichment worker still makes generated advice available without human approval. [Targeted logging changes](docs/alert-persistence-foundation.md#targeted-diagnostic-privacy) reduce sensitive diagnostics while leaving API responses unchanged.

The default API and worker commands still use direct LangChain clients.
[Opt-in gateway composition](docs/model-gateway.md#legacy-runtime-composition)
is prepared for offline testing of legacy RAG, chat and uploads. There is no
environment switch, CLI option or request parameter to enable it. It does not
activate the standalone registry, orchestration or security components.

### Nurse Chatbot Flow

The diagram describes the current API. The separate [bounded orchestration package](docs/agent-orchestration.md) supports completed-turn PostgreSQL history through an injected store. It has no API or dashboard connection.

```
Nurse types message  →  POST /chat  →  LangGraph Agent:
    START
      └─▶ llm_node (ChatOllama + 4 structured tools)
               │
               ├─▶ [tool calls?] YES → tool_executor (ToolNode)
               │       ├── get_patient_profile(patient_id)
               │       ├── get_medical_history(patient_id)
               │       ├── get_recent_alerts(patient_id)
               │       └── search_medical_knowledge(query)
               │       └─▶ llm_node (loop until no more tool calls)
               │
               └─▶ [tool calls?] NO → END
    →  Response + tools_used  →  Streamlit chat UI
```

---

## 🧩 Component Overview

| Component | File | Responsibility |
|-----------|------|----------------|
| **FastAPI App** | `app/backend/main.py` | Lifespan, router registration |
| **Database** | `app/backend/database.py` | Async engine, `async_sessionmaker`, env validation |
| **Ingestion** | `app/backend/ingestion_worker.py` | Owns Kafka delivery and its database pool |
| **Durable delivery** | `app/backend/services/kafka_delivery.py`, `durable_kafka_consumer.py` | Partition coordination, manual commits and record classification |
| **Standalone persistence** | `app/backend/services/alert_ingestion.py`, `rejection_persistence.py` | Idempotent alerts and durable rejection evidence |
| **Enrichment** | `app/backend/enrichment_worker.py` | Claims pending alerts and generates advice |
| **RAG Service** | `app/backend/services/rag_service.py` | pgvector similarity search + Ollama LLM (`MedicalRAG`) |
| **Alert History** | `app/backend/services/history.py` | PostgreSQL alert retrieval |
| **LLM Prompts** | `app/backend/services/prompts.py` | Clinical prompt templates (basic + enriched) |
| **LangGraph Agent** | `app/backend/agent/chatbot_graph.py` | `ChatbotGraphBuilder` class — StateGraph + MemorySaver |
| **Standalone authentication** | `app/backend/authentication/` | [Verifies JWT access tokens](docs/authentication.md) using local RSA keys. Includes a PostgreSQL identity-binding reader and an opt-in FastAPI dependency. The [test-only browser demo](docs/authentication.md#local-synthetic-security-demo) uses simulated data. No live provider or existing route integration. |
| **Standalone authorization** | `app/backend/authorization/` | [Derives an orchestration scope](docs/authorization.md) from independently supplied identity and trusted grants. An optional [PostgreSQL reader](docs/authorization.md#postgresql-authorization-records) loads trusted facts. No API integration. |
| **Model gateway** | `app/backend/model_gateway/` | [Bounded execution and accounting](docs/model-gateway.md) with separate registry adapters and [default-disabled legacy integration](docs/model-gateway.md#legacy-runtime-composition). |
| **Standalone public FAQ cache** | `app/backend/public_cache/` | [Synthetic public-only lookup and validation](docs/public-cache.md) with isolated PostgreSQL + pgvector definitions and a [controlled benchmark](docs/cache-verification.md). No application schema or activation. |
| **Standalone orchestration** | `app/backend/orchestration/` | Async LangGraph, scoped tools, turn budgets and completed-turn checkpoints |
| **Patient tools** | `app/backend/mcp_tools/patient_tools.py` | `PatientToolkit` class — `StructuredTool` wrappers |
| **Core Router** | `app/backend/routers/core.py` | `/` `/health` `/health/rag` `/history` `/upload` |
| **Patients Router** | `app/backend/routers/patients.py` | CRUD for Patient + MedicalHistory |
| **Chatbot Router** | `app/backend/routers/chatbot.py` | `POST /chat`, session management |
| **DB Models** | `app/backend/models.py` | SQLAlchemy 2.x ORM (Patient, MedicalHistory, ClinicalAlert, IngestionRejection) |
| **Schemas** | `app/backend/schemas.py` | Pydantic request/response validation |
| **Config** | `app/utils/config.py` | Environment variable loading with validation |
| **Retry** | `app/utils/retry.py` | Async retry decorator with exponential backoff + jitter |
| **PDF Ingestor** | `app/vector_db/ingest_pdf.py` | `PostgresRAGManager` — PDF → chunk → embed → pgvector |
| **Simulator** | `simulator.py` | Kafka vitals producer (round-robin, keyed by patient) |
| **DB Init** | `init_db.py` | Schema creation (pgvector extension + ORM tables) |

---

## 📁 Project Structure

```
sentinel-health-agent/
├── app/
│   ├── __init__.py                    # setup_logging() — shared named logger
│   ├── alert_presentation.py          # Shared alert display helpers
│   ├── backend/
│   │   ├── main.py                    # FastAPI app, lifespan, router registration
│   │   ├── database.py                # Async engine + async_sessionmaker
│   │   ├── models.py                  # SQLAlchemy 2.x ORM models (4 tables)
│   │   ├── schemas.py                 # Pydantic request/response schemas
│   │   ├── constants.py               # Kafka + app-level constants
│   │   ├── authentication/            # Standalone JWT verification and identity binding
│   │   ├── authorization/             # Trusted grants and patient scope
│   │   ├── orchestration/             # Standalone bounded agent and turn metadata
│   │   ├── agent/
│   │   │   └── chatbot_graph.py       # ChatbotGraphBuilder (LangGraph StateGraph)
│   │   ├── mcp_tools/
│   │   │   └── patient_tools.py       # PatientToolkit (LangChain StructuredTool wrappers)
│   │   ├── routers/
│   │   │   ├── core.py                # /health /history /upload endpoints
│   │   │   ├── patients.py            # /patients CRUD endpoints
│   │   │   └── chatbot.py             # /chat endpoints + session management
│   │   ├── services/
│   │   │   ├── advice_review.py       # Standalone in-memory review gate
│   │   │   ├── kafka_consumer.py      # Legacy consumer
│   │   │   ├── process_alerts.py      # Legacy enrichment-first pipeline
│   │   │   ├── kafka_delivery.py      # Manual offset commits
│   │   │   ├── durable_kafka_consumer.py # Record handling and eligibility
│   │   │   ├── alert_ingestion.py     # Standalone alert persistence
│   │   │   ├── rejection_persistence.py # Rejection evidence
│   │   │   ├── rag_service.py         # MedicalRAG class
│   │   │   ├── history.py             # AlertHistory class
│   │   │   └── prompts.py             # ClinicalPrompts class
│   │   └── store/                     # Reserved for future caching utilities
│   ├── dashboard/
│   │   ├── home.py                    # Landing page (Streamlit entrypoint)
│   │   └── pages/
│   │       ├── 1_Live_Alerts.py       # Real-time alert feed (auto-refreshes)
│   │       ├── 2_Patient_Onboarding.py # Register patients + medical history
│   │       ├── 3_Alert_History.py     # Per-patient alert timeline + charts
│   │       └── 4_Nurse_Chatbot.py     # LangGraph chatbot UI
│   ├── utils/
│   │   ├── config.py                  # Env config with required/optional validation
│   │   └── retry.py                   # Async retry with exponential backoff + jitter
│   └── vector_db/
│       ├── document_preparation.py    # Offline PDF preparation
│       ├── registry_contracts.py      # Revision identity and indexing configuration
│       ├── registry_models.py         # Separate knowledge registry metadata
│       ├── registry_reservations.py   # Explicit reservations, retries and failure fencing
│       ├── registry_staging.py        # Lease renewal, chunk batches and completeness checks
│       ├── registry_publication.py    # Atomic publication and explicit activation
│       ├── registry_retrieval.py       # Standalone search of compatible active indexes
│       ├── registry_hybrid.py          # Standalone dense and full-text rank fusion
│       ├── registry_answer.py          # Extractive answers and verified citations
│       ├── registry_query.py           # Standalone dense and hybrid text queries
│       ├── registry_ingestion.py      # Sequential PDF ingestion with an injected provider
│       ├── ollama_evidence_generator.py  # Pinned structured evidence selection
│       ├── ollama_embedding_provider.py  # Ordered embeddings with model identity checks
│       ├── ingest_pdf.py              # PostgresRAGManager — PDF → pgvector pipeline
│       └── data/
│           └── tachycardia_1.pdf      # Sample clinical knowledge PDF
├── docs/                              # Project state and persistence contracts
├── migrations/                        # SQL migrations
├── tests/                             # Unit and opt-in integration suites
├── simulator.py                       # Kafka vitals producer (round-robin)
├── init_db.py                         # DB schema setup
├── docker-compose.yml                 # PostgreSQL (pgvector) + Kafka + Kafka UI
├── pyproject.toml
├── requirements.txt
└── .env.example
```

---

## Offline PDF preparation

[`document_preparation.py`](app/vector_db/document_preparation.py) works independently of upload, retrieval, models and storage. Pass `PdfSource(path, source_name)` with a local `Path` and the original filename. `prepare_pdf` hashes and parses one byte snapshot. Neither the SHA-256 digest nor the filename identifies a logical document.

Preparation version 1 uses strict pypdf parsing and fixed windows of 1,000 characters with 100 characters of overlap by default. `PreparationConfig` records both settings and the version on each prepared document. Windows can split words and differ from the live recursive splitter. Pages start at 1 and include blank pages. Chunk ordinals start at 0 across the document. Offsets are zero-based Python string slices `[start:end]` in each page's extracted text. Whitespace-only windows are omitted. There is no OCR.

`prepare_batch` accepts up to 16 inputs and raises `ValueError` before opening files if the batch exceeds that limit. It returns one `PreparedDocument` or `PreparationFailure` per input in order, including duplicates. Unreadable files, invalid names, parser failures, encryption, empty extraction and limit violations produce per-file failures. Each PDF is limited to 16 MiB and 4,096 windows totaling at most 4 million characters including overlap. These limits do not bound the parser's internal memory use or runtime.

Run the synthetic tests with `PYTHON_DOTENV_DISABLED=1 python -m pytest -q tests/unit/test_document_preparation.py`.

## 🗄️ Database Schema

The [ORM models](app/backend/models.py) define four application tables for fresh installations. The RAG service manages the knowledge store separately.

The [knowledge registry](docs/knowledge-registry.md) defines a separate schema for documents, revisions, indexing versions and chunks. The [sequential ingestion coordinator](docs/knowledge-registry.md#sequential-ingestion) combines preparation, reservations, supplied embeddings, staging and atomic publication. The [Ollama embedding adapter](docs/knowledge-registry.md#ollama-embedding-adapter) verifies a tagged model and digest around each batch. Its tests use synthetic responses. Explicit activation can restore a retained version. The [standalone reader](docs/knowledge-registry.md#standalone-dense-retrieval) accepts a supplied vector and embedding identity and returns matching active chunks with source provenance. The [hybrid reader](docs/knowledge-registry.md#standalone-hybrid-retrieval) also takes raw text and combines dense and full-text ranks. The [standalone query services](docs/knowledge-registry.md#standalone-text-queries) embed raw text once with a caller-provided model. `RegistryQuery` passes the validated vector to the dense reader. `RegistryHybridQuery` also passes the original text to the hybrid reader. The [standalone answer service](docs/knowledge-registry.md#standalone-extractive-answers) uses dense search and an injected evidence selector to return verified quotes or an abstention. The optional [Ollama selector](docs/knowledge-registry.md#ollama-evidence-selection) uses separate system and user messages and a structured response schema. The registry remains outside application initialization and the live upload and retrieval paths.

| Table | Purpose |
| --- | --- |
| `patients` | Patient identity, demographics and contact details |
| `medical_history` | Patient-linked allergies, medications, conditions and history |
| `clinical_alerts` | Severity, measurement, optional advice, event identity and time, enrichment state, attempts, retry and lease fields, errors and completion time |
| `ingestion_rejections` | Rejection code, optional event UUID and payload fingerprint keyed by Kafka topic, partition and offset |

See [database invariants](docs/alert-persistence-foundation.md#database-invariants) and [deployment notes](docs/alert-persistence-foundation.md#deployment-and-recovery) for constraints and differences between fresh and migrated schemas.

---

## 🚀 Quick Start

These steps describe the existing host workflow. The [isolated synthetic demonstration](docs/compose-demo.md) has its own Compose file and initialization procedure. Use only one procedure per environment.

### Prerequisites
- Docker & Docker Compose
- Python 3.11+
- [Ollama](https://ollama.com/) for enrichment and optional API AI features

### 1. Configure Environment

```bash
cp .env.example .env
# Edit .env — set OLLAMA_HOST, POSTGRES_* credentials, table names
```

### 2. Start Infrastructure

```bash
docker-compose up -d
# Starts: PostgreSQL (with pgvector), Kafka (KRaft mode), Kafka UI
```

### 3. Pull Ollama Models (AI only)

```bash
ollama pull llama3.2
ollama pull nomic-embed-text
```

### 4. Install Python Dependencies

```bash
pip install -e .
# or: pip install -r requirements.txt
```

Runtime dependencies are pinned in `requirements.txt`. Install `requirements-dev.txt` for tests, Ruff, mypy and pre-commit. Direct pins do not lock transitive resolution.

### 5. Initialize a fresh database

For a verified new database, enable pgvector and create the four ORM tables, including `ingestion_rejections`.

```bash
python init_db.py
```

`init_db.py` uses `create_all` and does not upgrade existing table definitions. For an existing database, check [migration status](docs/PROJECT_STATE.md#deployment-and-verification-baseline) first. The retained synthetic database already has 001, 002, 007 and 008. Fresh ORM setup excludes the optional tracing tables. The standalone [conversation](docs/agent-orchestration.md#completed-turn-checkpoints), [authorization](docs/authorization.md#postgresql-authorization-records) and [external identity binding](docs/authentication.md#external-identity-bindings) schemas are outside application setup.

### 6. Controlled startup and shutdown

For a separately approved run only. All three processes use the PostgreSQL settings below. AI settings are `VECTOR_TABLE_NAME`, `OLLAMA_HOST`, `MEDICAL_EMBEDDING_MODEL` and `LLM_MODEL`.

| Process | Command | Additional requirements |
|---|---|---|
| API | `python -m uvicorn app.backend.main:app --host 127.0.0.1 --port 8000` | Optional AI settings for chat and indexing. No Kafka. Restart after failed RAG initialization to retry. |
| Ingestion | `python -m app.backend.ingestion_worker` | Explicit `KAFKA_BOOTSTRAP_SERVERS` and `KAFKA_CONSUMER_TOPIC`. No AI. |
| Enrichment | `python -m app.backend.enrichment_worker` | AI settings, available models and vector store. No Kafka. |

1. Verify the target database, alert workflow and rejection schema. **Do not rerun 001, 002, 007 or 008 on the retained database.** Preserve existing data, the knowledge base and backups.
2. Confirm [legacy writers are stopped and the enrichment queue is isolated](docs/alert-persistence-foundation.md#writer-and-queue-isolation). A fresh Kafka topic alone cannot isolate database work.
3. Verify the cluster, topic and inactive group `sentinel-alert-ingestion-v1`. For a new topic only, initialize approved starting offsets for **every partition** under separate approval and independently read them back before first ingestion. There is [no automatic reset](docs/alert-persistence-foundation.md#offsets-and-lifecycle). Preserve committed positions on restart.
4. Run each process in its own terminal. Start the API, check `/health` and confirm registered synthetic patients. This endpoint checks only the API and database. The optional `/health/rag` probe can invoke models. Start ingestion and confirm assignment separately. For a pending-alert demonstration, publish the finite demo below and inspect history before starting enrichment. For continuous operation start the simulator last.
5. Stop publishing, close Streamlit and let ingestion catch up. Send SIGINT or SIGTERM to ingestion and wait for drain, commits and exit. Verify group inactivity and offsets. If enrichment is running, signal it and wait for cleanup. Stop Uvicorn with Ctrl+C and verify shutdown. Docker and Ollama are managed separately.

Keep both `vitals_stream` and the historical E6 topic separate. The E6
consumer-group position no longer exists. Verify the [controlled topic identity](docs/operations-batch1.md#gate-2b-new-topic-and-initial-offset)
and [last verified position](docs/operations-activation.md#batch-2-controlled-activation)
before a separately approved restart. Stop on missing or changed offsets.
Keep all overrides process-local.

### 7. (Optional) Ingest Medical PDFs

Upload via the dashboard, or directly via API:

```bash
curl -X POST http://localhost:8000/upload -F "file=@your_guidelines.pdf"
```

> A sample `tachycardia_1.pdf` is already included in `app/vector_db/data/`.

### 8. Publish synthetic readings

Pass the approved broker list, topic and registered synthetic ID explicitly. The simulator does not verify registration or whether an ID is synthetic. These shell variables must already be set.

```bash
python simulator.py --bootstrap-servers "$KAFKA_BOOTSTRAP_SERVERS" --topic "$KAFKA_CONSUMER_TOPIC" --patient-id "$SYNTHETIC_ID" --demo
python simulator.py --bootstrap-servers "$KAFKA_BOOTSTRAP_SERVERS" --topic "$KAFKA_CONSUMER_TOPIC" --patient-id "$SYNTHETIC_ID"
```

Choose one mode. The demo takes one ID and sends normal, critical, identical critical replay and a JSON object missing required fields. Expect one new pending alert and one rejection with enrichment stopped. Each run generates fresh identities. Each send waits up to 10 seconds for broker confirmation after enqueue. Flush and close each have a 10-second budget. A timeout leaves delivery uncertain. Broker confirmation alone cannot prove database persistence.

Without `--demo`, repeat `--patient-id` for multiple patients. Continuous sends are asynchronous.

### 9. Launch the Dashboard

Choose **Operations → Evaluation & benchmarks** for historical evidence.
Select a scripted case to inspect its ranking, execution stages and synthetic
reference verdict. The benchmark cannot grade free-form clinical advice.
For the protected live overview and tracked **Alert explorer**, follow the [two-terminal Operations walkthrough](docs/operations.md#clinical-dashboard-and-live-operations).
The ordinary API omits both optional read routes.

[Durable attempt timelines](docs/operations.md#durable-attempt-correlation) require
separately approved migration 007 and independent `--trace-attempts` options on
the worker and Operations host. Alternatively, `--trace-details` includes
007 and requires [008](docs/operations.md#ai-execution-details) for observed
top-two cosine distances and provider-reported generation statistics.
Both modes default off. No existing history is reconstructed. See the [gated rehearsal](docs/operations.md#disposable-attempt-verification)
for disposable PostgreSQL and scripted browser verification. A separate
[one-shot LAN Ollama demonstration](docs/ollama-attempt.md) uses two synthetic
guidelines and one traced alert to show observed retrieval and generation
times in the protected explorer. The [normal application activation plan](docs/operations-activation.md)
uses the existing Kafka consumer, simulator, enrichment worker and Operations
host. It requires separate approval for retained data changes.

The Streamlit process uses `SENTINEL_BACKEND_URL` (default `http://127.0.0.1:8000`). Set it only to a trusted API. Live Alerts refreshes the feed on a timer. Refresh patients separately for new registrations. Chat resets always clear local state and report whether the API acknowledged deletion.

```bash
python -m streamlit run app/dashboard/home.py --server.address 127.0.0.1 --server.port 8501
# Open http://127.0.0.1:8501 and select Alert History
```

---

## 📡 API Reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/` | Agent status |
| `GET` | `/health` | API and database readiness only (Kafka fields null) |
| `GET` | `/health/rag` | RAG health (embeddings, vector store, LLM) |
| `GET` | `/history` | Alert history — all patients if no `patient_id` param |
| `POST` | `/upload` | Upload PDF for RAG knowledge base indexing |
| `POST` | `/patients` | Register new patient |
| `GET` | `/patients` | List all patients |
| `GET` | `/patients/{id}` | Get patient by ID |
| `PUT` | `/patients/{id}` | Update patient demographics |
| `POST` | `/patients/{id}/history` | Upsert medical history. Omitted fields survive updates, explicit JSON null clears a field |
| `GET` | `/patients/{id}/history` | Get patient medical history |
| `POST` | `/chat` | Send nurse message to LangGraph agent |
| `DELETE` | `/chat/{session_id}` | Clear conversation history (idempotent) |
| `GET` | `/chat/sessions` | List active chat session IDs |

---

## 🤖 LangGraph Agent — How It Works

The Nurse Chatbot uses a **ReAct-style LangGraph `StateGraph` built by `ChatbotGraphBuilder`**:

```
AgentState:
  messages    → Full conversation history (add_messages reducer — appends, never replaces)
  patient_id  → Which patient the nurse is consulting about
  tools_used  → structured tools called this turn (returned to UI for transparency)

Graph:
  START → llm_node → (conditional) → tool_executor → llm_node → ... → END

Checkpointer: MemorySaver (keyed by session_id)
              Preserves full conversation history across multiple HTTP requests
```

```python
# Build and compile
toolkit  = PatientToolkit(session, rag_service)
compiled = ChatbotGraphBuilder(toolkit.get_tools()).build()
```

**Available structured tools**

LangGraph’s `ToolNode` executes four LangChain `StructuredTool` wrappers in process. The `mcp_tools` directory contains these local tools. The separate [synthetic MCP adapter](docs/agent-orchestration.md#synthetic-mcp-executor) uses the official Python SDK. [Controlled tests](docs/agent-orchestration.md#controlled-phase-11-results) exercised local stdio and completed-turn persistence together with a synthetic model. The adapter remains disconnected from the live tools and routes.

| Tool | Description |
|------|-------------|
| `get_patient_profile` | Demographics — name, DOB, gender, contact info |
| `get_medical_history` | Allergies, medications, chronic conditions, notes |
| `get_recent_alerts` | Latest N vital sign alerts with AI advice |
| `search_medical_knowledge` | RAG similarity search over clinical PDFs |

---

## 🎛️ Simulator Configuration

| Env Variable | Default | Description |
|---|---|---|
| `SEND_INTERVAL_SECONDS` | `2` | Seconds between full patient cycles |
| `CRITICAL_CHANCE` | `0.10` | Probability of CRITICAL reading (HR 121–160 BPM) |
| `WARNING_CHANCE` | `0.15` | Probability of WARNING reading (HR 101–120 BPM) |

**Key design decisions:**
- **Round-robin per cycle** — each supplied patient receives one reading per cycle.
- **Kafka key = `patient_id`** — routes all readings for the same patient to the same partition, preserving per-patient message ordering.
- **Monotonic timing** — `time.monotonic()` keeps the cycle interval accurate even when multiple patients are in the pool.
- **Startup validation** — probability values are validated at import time; the process exits fast with a clear error if misconfigured.

---

## 🐳 Docker Services

The host workflow uses `docker-compose.yml`. See [compose.demo.yaml](compose.demo.yaml) for isolated application services.

```yaml
services:
  db:         # pgvector/pgvector:pg17 — PostgreSQL with pgvector extension
  kafka:      # apache/kafka:3.7.1 — KRaft mode (no Zookeeper required)
  kafka-ui:   # provectuslabs/kafka-ui — browse topics and messages in browser
```

---

## 🔧 Environment Variables

| Variable | Required when used by the process | Description |
|----------|----------|-------------|
| `SENTINEL_BACKEND_URL` | ❌ | Dashboard API base URL |
| `POSTGRES_HOST` | ✅ | PostgreSQL host |
| `POSTGRES_USER_NAME` | ✅ | DB username |
| `POSTGRES_PASSWORD` | ✅ | DB password |
| `POSTGRES_DB` | ✅ | Database name |
| `POSTGRES_CLINICAL_ALERTS_TABLE` | ✅ | Alerts table name |
| `POSTGRES_PATIENTS_TABLE` | ❌ | Patients table (default: `patients`) |
| `POSTGRES_MEDICAL_HISTORY_TABLE` | ❌ | History table (default: `medical_history`) |
| `VECTOR_TABLE_NAME` | ✅ | pgvector embeddings table name |
| `KAFKA_BOOTSTRAP_SERVERS` | ✅ | Kafka broker address (e.g. `localhost:9092`) |
| `KAFKA_CONSUMER_TOPIC` | ✅ | Ingestion topic (e.g. `vitals_stream`) |
| `OLLAMA_HOST` | ✅ | Ollama server URL (e.g. `http://192.168.x.x:11434`) |
| `MEDICAL_EMBEDDING_MODEL` | ✅ | Embedding model (e.g. `nomic-embed-text`) |
| `LLM_MODEL` | ✅ | LLM for alerts + chatbot (e.g. `llama3.2`) |
| `NO_PROXY` | ❌ | Bypass proxy for Ollama host |
| `LOG_LEVEL` | ❌ | Logging level (default: `INFO`) |

---

## 💡 Future development

Follow the [immediate roadmap](docs/PROJECT_STATE.md#immediate-roadmap) for review and remaining verification limits. The ideas below are unprioritized suggestions.

| Feature | Why It's Interesting |
|---------|----------------------|
| **SBAR Report Generation** | LangGraph multi-step autonomous reasoning per CRITICAL alert |
| **Multi-vital analysis** | Use existing SpO2 readings and add BP; detect dangerous vital combinations |
| **Human-in-the-loop** | `interrupt()` node before saving AI advice — nurse approves/edits |
| **RAG evaluation page** | Show retrieved chunks + similarity scores per alert |
| **MCP application integration** | Evaluate authorized patient tools after security review and explicit activation approval |

---

## 📄 License

MIT License
