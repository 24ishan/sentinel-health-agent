# Sentinel Health Agent — Engineering instructions

These are the canonical engineering rules for developers and AI assistants.

## Session startup

1. Read this file and [project state](docs/PROJECT_STATE.md). Check the current branch and working tree with `git status --short --branch`.
2. Use the current request to determine scope. Documentation provides context and never authorizes future work.
3. Consult subsystem documentation as needed and inspect the relevant source before proposing changes. Avoid unrelated audits.

## Documentation workflow

- For every implementation task, assess which user instructions, architecture descriptions, contracts, examples and verification procedures the change affects. Update affected documentation in the same scope without waiting for a separate request. When a procedure changes, update the instructions and skills that rely on it.
- Describe implemented architecture in stable terms in the README. Keep detailed contracts and verification commands in subsystem documentation. Link to project state for current milestones and priorities. Avoid duplicating status or editing unaffected files.
- After a verified merge, CI result or activation, reconcile the milestone, roadmap and verification baseline in project state. Update it when deployment status or priorities change or a new regression baseline is established. Routine sessions need no entry.
- Use Git history for merges and hosted CI results for the specific revision and event. Distinguish local checks, hosted checks, controlled activation and wider deployment. Preserve historical evidence and limitations. Never record planned events as completed.
- Before declaring work ready, compare the full change with affected documentation, instructions, skills and verification evidence. Check links and examples, resolve contradictions in scope and report any remaining gaps.

## 1. Project Context

This is an existing Python-based health monitoring and AI assistant project.

Verified technologies and components include:
- Python
- FastAPI backend
- LangChain and LangGraph
- Ollama for local LLM and embedding models
- PostgreSQL with pgvector
- Kafka for event streaming
- Streamlit dashboard
- SQLAlchemy and Pydantic

Important project locations:
- `app/backend/` — backend application
- `app/backend/agent/` — LangGraph agent
- `app/backend/mcp_tools/` — patient-related tool functions
- `app/backend/services/` — backend services, including RAG and Kafka
- `app/backend/routers/` — API routes
- `app/dashboard/` — Streamlit interface
- `app/utils/` — shared utilities
- `app/vector_db/` — document ingestion and vector-related resources
- `docker-compose.yml` — infrastructure services
- `requirements.txt` and `pyproject.toml` — Python dependencies and configuration

These are orientation notes, not a substitute for inspecting the actual source code.

## 2. Understand Before Changing

- Inspect the relevant source files before proposing modifications.
- Explain how the existing implementation works before changing it.
- Trace relevant function calls, dependencies, and data flow where necessary.
- Do not invent functionality, architecture, or implementation details.
- If something is unclear, ask rather than assume.

## 3. Preserve Existing Functionality

- Never rewrite entire modules when a focused change is sufficient.
- Avoid unnecessary refactoring, abstractions, and code restructuring.
- Preserve existing APIs, interfaces, behavior, and compatibility unless explicitly asked otherwise.
- Do not remove existing functionality without explaining the impact and obtaining approval.
- Do not introduce new dependencies without explaining their purpose and alternatives.

## 4. Change Workflow

Before implementing a significant change:
1. Explain the problem and existing implementation.
2. Identify the files that need modification.
3. Describe the proposed solution and its trade-offs.
4. Identify potential risks and affected functionality.
5. Wait for approval when the change is substantial or potentially destructive.

After implementation:
1. Summarize every significant change.
2. Explain important design decisions and trade-offs.
3. Identify any assumptions or limitations.
4. Explain how to verify the changes.

## 5. Testing and Code Quality

- Write or update tests for new functionality and bug fixes.
- Run relevant pytest tests after changes.
- Run Ruff checks on relevant modified Python files.
- Do not claim tests passed unless they were actually executed.
- If tests cannot run because dependencies or infrastructure are unavailable, explain why.
- Avoid unrelated formatting or linting changes.

## 6. Environment and Security

- Never expose, print, copy, or commit secrets, credentials, tokens, or passwords.
- Never modify `.env` or other environment-specific configuration files without explicit approval.
- Treat `.env.example` as a template, not a source of real credentials.
- Do not overwrite local configuration or existing user data.
- Do not run destructive database, filesystem, or Git commands without explaining their impact and obtaining approval.

## 7. Git Safety

- Inspect Git status before making changes.
- Preserve existing uncommitted work.
- Do not reset, rebase, force-push, or discard changes without explicit approval.
- Work on the currently selected branch unless instructed otherwise.
- Do not commit or push changes without the user's approval.

## 8. Learning and Communication

The project owner is an experienced Python/backend engineer returning to software engineering and learning AI engineering.

- Explain unfamiliar AI concepts and implementation decisions clearly.
- Connect new concepts to Python, backend engineering, and AWS concepts when useful.
- Prefer incremental, understandable changes over large automated modifications.
- Do not silently perform multiple unrelated tasks.
- Keep the user informed and let them review significant changes.

## 9. Context and Reporting Efficiency

- Reuse established repository context and inspect only relevant files. Avoid redundant repository-wide audits.
- Keep progress updates and reports concise. Cover significant changes, tests, risks, deviations and Git status.
- Avoid reproducing entire files unless requested.
- Never sacrifice correctness, necessary investigation, testing or security for token efficiency.
