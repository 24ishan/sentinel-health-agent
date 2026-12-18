"""Opt-in schema checks on fresh disposable PostgreSQL 17 databases only."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

import test_alert_migration as migration
from app.vector_db.document_preparation import PreparationConfig
from app.vector_db.registry_contracts import IndexConfiguration
from app.vector_db.registry_models import RegistryBase

server = migration.server
pytestmark = migration.pytestmark
MIGRATION = (
    Path(__file__).resolve().parents[2] / "migrations/003_knowledge_registry.sql"
).read_text()
CONFIG = IndexConfiguration(
    preparation=PreparationConfig(),
    parser_name="synthetic",
    parser_version="1",
    embedding_provider="synthetic",
    model_name="test-α",
    model_sha256="a" * 64,
)


@pytest.fixture(scope="module")
def databases(server):
    databases = {kind: server.new_database() for kind in ("orm", "sql")}

    async def create_orm():
        engine = server.engine(databases["orm"])
        try:
            async with engine.begin() as connection:
                await connection.run_sync(RegistryBase.metadata.create_all)
        finally:
            await engine.dispose()

    for kind, database in databases.items():
        with server.connect(database) as conn:
            conn.execute("CREATE EXTENSION vector")
            conn.execute("""
                CREATE TABLE synthetic_legacy AS
                SELECT i AS id, 'sample-' || i AS content, ARRAY[i, -i]::vector(2) AS embedding
                FROM generate_series(1,3) AS i
            """)
            snapshot = (
                "SELECT id, content, embedding::text FROM synthetic_legacy ORDER BY id"
            )
            before = conn.execute(snapshot).fetchall()
            if kind == "orm":
                asyncio.run(create_orm())
            else:
                conn.execute(MIGRATION)
                assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            assert len(before) == 3 and conn.execute(snapshot).fetchall() == before
    return databases


def schema(conn):
    columns = conn.execute("""
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               pg_get_expr(d.adbin, d.adrelid)
        FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
        LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
          AND c.relname LIKE 'knowledge_%' AND a.attnum > 0
        ORDER BY c.relname, a.attnum
    """).fetchall()
    constraints = conn.execute("""
        SELECT c.relname, k.conname, pg_get_constraintdef(k.oid)
        FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
        WHERE c.relnamespace = 'public'::regnamespace AND c.relname LIKE 'knowledge_%'
        ORDER BY c.relname, k.conname
    """).fetchall()
    triggers = conn.execute("""
        SELECT pg_get_triggerdef(t.oid), pg_get_functiondef(t.tgfoid)
        FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
        WHERE c.relnamespace = 'public'::regnamespace AND c.relname LIKE 'knowledge_%'
          AND NOT t.tgisinternal ORDER BY t.tgname
    """).fetchall()
    return columns, constraints, triggers


def test_matching_schemas(server, databases):
    with (
        server.connect(databases["orm"]) as orm,
        server.connect(databases["sql"]) as sql,
    ):
        actual = schema(orm)
        for orm_rows, sql_rows in zip(actual, schema(sql), strict=True):
            for left, right in zip(orm_rows, sql_rows, strict=True):
                assert left == right
        assert len(actual[2]) == 3
        assert any(row[2] == "vector(768)" for row in actual[0])


@pytest.fixture(params=["orm", "sql"])
def conn(server, databases, request):
    with server.connect(databases[request.param]) as connection:
        yield connection


def document(conn):
    doc, revision = uuid4(), uuid4()
    row = conn.execute(
        "INSERT INTO knowledge_documents (id, display_name) VALUES (%s, 'Guide') "
        "RETURNING active_index_id, publication_generation",
        (doc,),
    ).fetchone()
    assert row == (None, 0)
    conn.execute(
        "INSERT INTO knowledge_revisions (id, document_id, content_sha256, source_name) VALUES (%s, %s, %s, 'original.pdf')",
        (revision, doc, "c" * 64),
    )
    return doc, revision


def index_row(
    conn, doc, revision, status="READY", token=None, expiry=None, config=CONFIG
):
    index = uuid4()
    conn.execute(
        """
        INSERT INTO knowledge_indexes
        (id, document_id, revision_id, configuration, config_sha256, expected_chunks,
         expected_pages, status, ownership_token, lease_expires_at, captured_generation)
        VALUES (%s, %s, %s, %s, %s, 1, 2, %s, %s, %s, 0)
    """,
        (
            index,
            doc,
            revision,
            config.canonical_json(),
            config.fingerprint,
            status,
            token,
            expiry,
        ),
    )
    return index


def test_document_scope_and_immutable_revision(conn):
    doc, revision = document(conn)
    other, _ = document(conn)
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(
            "INSERT INTO knowledge_revisions (id, document_id, content_sha256, source_name) VALUES (%s, %s, %s, 'original.pdf')",
            (uuid4(), doc, "c" * 64),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "UPDATE knowledge_revisions SET content_sha256=%s WHERE id=%s",
            ("d" * 64, revision),
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        index_row(conn, other, revision)
    index = index_row(conn, doc, revision)
    with pytest.raises(psycopg.errors.UniqueViolation):
        index_row(conn, doc, revision)
    index_row(conn, doc, revision, config=replace(CONFIG, model_sha256="b" * 64))
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute(
            "UPDATE knowledge_documents SET active_index_id=%s, publication_generation=1 WHERE id=%s",
            (index, other),
        )


def test_generation_guards(conn):
    doc, revision = document(conn)
    index = index_row(conn, doc, revision)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO knowledge_documents (id, display_name, publication_generation) VALUES (%s, 'Bad', 1)",
            (uuid4(),),
        )
    change = "UPDATE knowledge_documents SET active_index_id=%s, publication_generation=%s WHERE id=%s"
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(change, (index, 0, doc))
    conn.execute(change, (index, 1, doc))
    for generation in (0, 1, 3):
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(change, (None, generation, doc))
    conn.execute(change, (None, 2, doc))
    conn.execute(change, (index, 3, doc))


@pytest.mark.parametrize("status", ["RESERVED", "STAGING", "READY", "FAILED"])
def test_ownership(conn, status):
    doc, revision = document(conn)
    token, expiry = uuid4(), datetime.now(timezone.utc)
    for owner, lease in ((None, None), (token, None), (None, expiry), (token, expiry)):
        valid = (
            (owner is not None)
            == (lease is not None)
            == (status in {"RESERVED", "STAGING"})
        )
        if valid:
            index_row(conn, doc, revision, status, owner, lease)
        else:
            with pytest.raises(psycopg.errors.CheckViolation):
                index_row(conn, doc, revision, status, owner, lease)


def test_revision_provenance(conn):
    doc, revision = document(conn)
    lookup = "SELECT id, source_name, created_at FROM knowledge_revisions WHERE document_id=%s"
    original = conn.execute(lookup, (doc,)).fetchone()
    assert original[:2] == (revision, "original.pdf")
    assert original[2].utcoffset() is not None
    insert = """INSERT INTO knowledge_revisions (id, document_id, content_sha256, source_name)
                VALUES (%s, %s, %s, %s)"""
    for name in ("original.pdf", "renamed.pdf"):
        assert (
            conn.execute(
                insert
                + " ON CONFLICT (document_id, content_sha256) DO NOTHING RETURNING id",
                (uuid4(), doc, "c" * 64, name),
            ).fetchone()
            is None
        )
    for name in ("  ", "folder/file.pdf", r"folder\file.pdf"):
        with pytest.raises(psycopg.errors.CheckViolation) as error:
            conn.execute(insert, (uuid4(), doc, "d" * 64, name))
        assert error.value.diag.constraint_name == "ck_revisions_source"
    for change in ("source_name='new.pdf'", "created_at=now()"):
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                f"UPDATE knowledge_revisions SET {change} WHERE id=%s", (revision,)
            )
    assert conn.execute(lookup, (doc,)).fetchall() == [original]


def test_manifest_constraints(conn):
    doc, revision = document(conn)
    # Invalid INSERTs exercise the named checks without invoking the update guard.
    for constraint, overrides in (
        ("counts", {"chunks": 0}),
        ("counts", {"pages": 0}),
        ("generation", {"generation": -1}),
        ("attempts", {"attempts": 0}),
        ("hash", {"digest": "0" * 64}),
        ("config_fields", {"config": '{"dimension":768}'}),
        ("dimension", {"config": CONFIG.canonical_json().replace("768", "384")}),
    ):
        fields = dict(
            id=uuid4(),
            doc=doc,
            revision=revision,
            chunks=1,
            pages=2,
            generation=0,
            attempts=1,
            config=CONFIG.canonical_json(),
        )
        fields.update(overrides)
        fields.setdefault("digest", sha256(fields["config"].encode()).hexdigest())
        with pytest.raises(psycopg.errors.CheckViolation) as error:
            conn.execute(
                """
                INSERT INTO knowledge_indexes
                    (id, document_id, revision_id, configuration, config_sha256, expected_chunks,
                     expected_pages, status, attempts, captured_generation)
                VALUES (%(id)s, %(doc)s, %(revision)s, %(config)s, %(digest)s, %(chunks)s,
                        %(pages)s, 'READY', %(attempts)s, %(generation)s)
            """,
                fields,
            )
        assert error.value.diag.constraint_name == "ck_indexes_" + constraint
    with pytest.raises(psycopg.errors.CheckViolation):
        index_row(conn, doc, revision, "OTHER")


def test_index_identity_and_lifecycle(conn):
    doc, revision = document(conn)
    other, other_revision = document(conn)
    index = index_row(conn, doc, revision, "FAILED")
    changed = replace(CONFIG, model_name="different")
    for change, values in (
        ("id=%s", (uuid4(),)),
        ("document_id=%s", (other,)),
        ("revision_id=%s", (other_revision,)),
        ("document_id=%s, revision_id=%s", (other, other_revision)),
        ("configuration=%s", (changed.canonical_json(),)),
        ("config_sha256=%s", (changed.fingerprint,)),
        (
            "configuration=%s, config_sha256=%s",
            (changed.canonical_json(), changed.fingerprint),
        ),
        ("expected_chunks=2", ()),
        ("expected_pages=3", ()),
    ):
        with pytest.raises(psycopg.errors.CheckViolation) as error:
            conn.execute(
                f"UPDATE knowledge_indexes SET {change} WHERE id=%s", (*values, index)
            )
        assert error.value.diag.constraint_name == "guard_indexes"
    token = uuid4()
    row = conn.execute(
        """
        UPDATE knowledge_indexes SET status='RESERVED', attempts=attempts+1,
            ownership_token=%s, lease_expires_at=now()+interval '1 minute', captured_generation=1
        WHERE id=%s RETURNING attempts, ownership_token, config_sha256
    """,
        (token, index),
    ).fetchone()
    assert row == (2, token, CONFIG.fingerprint)


def test_chunks(conn):
    doc, revision = document(conn)
    index = index_row(
        conn, doc, revision, "STAGING", uuid4(), datetime.now(timezone.utc)
    )
    chunk = "INSERT INTO knowledge_chunks (index_id, ordinal, page_number, start_offset, end_offset, content, embedding) VALUES (%s, %s, %s, %s, %s, 'αβ', %s::vector)"
    vector = "[" + ",".join(["1"] * 768) + "]"
    row = (index, 0, 1, 5, 7, vector)
    conn.execute(chunk, row)
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(chunk, row)
    for position in ((-1, 1, 5, 7), (1, 0, 5, 7), (1, 1, -1, 1), (1, 1, 5, 8)):
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(chunk, (index, *position, vector))
    with pytest.raises(psycopg.DataError):
        conn.execute(chunk, (index, 1, 1, 5, 7, "[1,2]"))


def test_migration_rolls_back_late_collision(server):
    with server.connect(server.new_database()) as conn:
        conn.execute("CREATE EXTENSION vector")
        conn.execute("CREATE TABLE knowledge_chunks (sentinel integer)")
        with pytest.raises(psycopg.errors.DuplicateTable):
            conn.execute(MIGRATION)
        conn.execute("ROLLBACK")
        assert conn.execute(
            "SELECT to_regclass('public.knowledge_documents')"
        ).fetchone() == (None,)
