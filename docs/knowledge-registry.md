# Knowledge registry schema

[RegistryBase](../app/vector_db/registry_models.py) owns separate PostgreSQL metadata. [Migration 003](../migrations/003_knowledge_registry.sql) defines the same four tables and identity guards in a single transaction. Both require pgvector to be installed already. Neither path runs from `init_db.py`, application startup, upload or retrieval. The migration does not read or alter legacy vectors or alert tables.

## Identity and configuration

- **Document** — supply the same UUID on every retry and replacement. The display name can change. A filename or digest cannot establish logical ownership.
- **Revision** — a document UUID and the SHA-256 of the PDF bytes identify a revision. A second document may use the same content. The first insert records the original PDF basename in `source_name` and a timezone-aware `created_at` defaulting to PostgreSQL `now()`. A trigger rejects revision updates. For a retry or rename, future writers must reuse the existing revision on conflict and preserve both fields. The name is provenance only.
- **Index** — a revision and configuration SHA-256 identify an indexing version. An update trigger freezes the index UUID, document and revision IDs, canonical configuration and digest, and expected chunk and page counts. Lifecycle state, attempts, token, lease expiry and captured generation remain available for guarded updates. Composite foreign keys tie the index to its revision's document and the active pointer to an index of that same document.
- **Chunk** — the primary key is the index UUID and zero-based ordinal. Page numbers start at one. The exclusive end offset minus the start offset must equal the content length in characters. Each embedding has 768 dimensions.

Use [IndexConfiguration](../app/vector_db/registry_contracts.py) to produce compact, recursively key-sorted JSON encoded as UTF-8. It includes the preparation version, size and overlap, parser name and version, embedding provider, model name, resolved lowercase SHA-256 digest and dimension. Preserve the exact text for hashing. The database checks its digest, required keys, model digest format and dimension. The typed contract supplies canonical serialization and validates inputs. No model is contacted or authenticated. Equal vector dimensions alone do not establish compatibility.

## Boundaries for future writers

Attempts start at one. `RESERVED` and `STAGING` require both an ownership token and a lease expiry. `READY` and `FAILED` require both fields to be null. These constraints describe row shape. They do not enforce transition order, lease freshness or completeness.

A new document starts at generation zero without an active index. A guard rejects document ID changes, generation decreases, jumps larger than one and active pointer changes without an increment. A future publisher must check ownership, eligibility, exact chunk coverage and the captured generation before switching the pointer and incrementing the generation in one atomic operation. Every explicit replacement or rollback must increment it, even when returning to an earlier index. This prevents a stale writer from relying on a pointer that has changed away and back. The schema alone does not enforce that the target is ready or perform that comparison.

## Verification

The [offline tests](../tests/unit/test_knowledge_registry.py) use synthetic identities and compile DDL without connecting to PostgreSQL. Run with `PYTHON_DOTENV_DISABLED=1 python -m pytest -q tests/unit/test_knowledge_registry.py`.

The [disposable schema tests](../tests/integration/test_knowledge_registry_postgres.py) require separate approval and the existing isolated PostgreSQL 17 fixture. They compare ORM and migration catalogs, exercise constraints and triggers, check rollback on a late object collision and compare three synthetic legacy rows across schema creation. The local PostgreSQL 17.8 run passed all 22 cases. Exact catalog comparison exposed a quoted ORM generation default. The ORM now uses numeric SQL literals for generation and attempts. Column definitions including defaults, constraints, triggers and trigger functions matched after correction. Invalid manifest inserts check named constraints independently of the update guard. Tests also verified first-name retention, lifecycle field updates, rollback and preservation of the three synthetic rows. These tests cannot establish preservation on the application database. See [project state](PROJECT_STATE.md#deployment-and-verification-baseline) for verification status.
