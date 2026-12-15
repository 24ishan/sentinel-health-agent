
# Sentinel Health Agent — Copilot Instructions

This is an existing Python-based health monitoring and AI assistant project.

Verified technologies include FastAPI, LangChain, LangGraph, Ollama, PostgreSQL/pgvector, Kafka, and Streamlit.

Follow these rules when working in this repository:

1. Inspect relevant source files and explain the existing implementation before modifying it.
2. Understand the affected functions, dependencies, and data flow before proposing changes.
3. Never rewrite entire modules when a focused change is sufficient.
4. Preserve existing functionality, APIs, and interfaces unless explicitly instructed otherwise.
5. Do not introduce dependencies without explaining why they are needed and considering alternatives.
6. Write or update tests for new functionality and bug fixes.
7. Run relevant pytest tests and Ruff checks after Python changes. Never claim checks passed unless they were executed.
8. Explain significant changes, design decisions, risks, and trade-offs.
9. Never expose secrets, credentials, tokens, or passwords.
10. Never modify `.env` or environment-specific configuration files without explicit approval.
11. Inspect Git status and preserve existing work. Never perform destructive Git operations without approval.
12. Prefer small, incremental, understandable changes over large automated rewrites.

When uncertain about existing behavior or project architecture, inspect the source code instead of guessing.

Help the project owner understand the implementation rather than simply generating code.
