"""Separately authorized disposable PG17 only. No application DSN or server."""

import asyncio
from pathlib import Path
from unittest.mock import patch

import psycopg
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

import test_authorization_postgres as authorization

with patch("dotenv.load_dotenv"):
    from app.backend.authentication.postgres import PostgresBindingReader
    from app.backend.authentication.service import IdentityBinding


# Reuse the owned container, fresh database, 005 seed and unrelated xmin check.
server = authorization.server
database = authorization.database
pytestmark = authorization.pytestmark
DDL = (
    Path(__file__).resolve().parents[2] / "migrations/006_identity_bindings.sql"
).read_text()
ISSUER = "https://issuer.invalid/Tenant"
SUBJECT = "Subject'A"
PAIR = (ISSUER, SUBJECT)
INSERT = """
    INSERT INTO public.auth_identity_bindings (issuer, subject, principal)
    VALUES (%s, %s, %s) RETURNING active
"""


def test_transactional_migration_and_preservation(server, database):
    with server.connect(database) as conn:
        snapshot = "SELECT principal, active, xmin::text FROM auth_identities ORDER BY principal"
        before = conn.execute(snapshot).fetchall()
        with pytest.raises(psycopg.errors.DivisionByZero):
            conn.execute(DDL.replace("COMMIT;", "SELECT 1/0; COMMIT;"))
        conn.execute("ROLLBACK")
        assert conn.execute(
            "SELECT to_regclass('public.auth_identity_bindings'), "
            "to_regprocedure('public.reject_binding_replacement()')"
        ).fetchone() == (None, None)
        assert conn.execute(snapshot).fetchall() == before
        conn.execute(DDL)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert conn.execute(snapshot).fetchall() == before


@pytest.fixture
def bindings(server, database):
    with server.connect(database) as conn:
        conn.execute(DDL)
        assert conn.execute(INSERT, (*PAIR, "Demo")).fetchone() == (False,)
        conn.execute("INSERT INTO auth_identities VALUES ('Independent', true)")
        conn.execute(INSERT, (ISSUER, "Separate", "Independent"))
        preserve = """
            SELECT principal, active, xmin::text FROM auth_identity_bindings
            WHERE subject='Separate'
        """
        before = conn.execute(preserve).fetchall()
        assert len(before) == 1
        yield database
        assert conn.execute(preserve).fetchall() == before


def test_unique_pair_foreign_key_and_profile(server, bindings):
    with server.connect(bindings) as conn:
        for principal in ("Demo", "Other"):
            with pytest.raises(psycopg.errors.UniqueViolation):
                conn.execute(INSERT, (*PAIR, principal))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(INSERT, (ISSUER, "Unknown", "Missing"))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute("DELETE FROM auth_identities WHERE principal='Independent'")
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "UPDATE auth_identities SET principal='Recycled' WHERE principal='Independent'"
            )
        for pair in (
            ("http://issuer.invalid", SUBJECT),
            ("https://", SUBJECT),
            ("https://user@issuer.invalid", SUBJECT),
            (ISSUER + "#f", SUBJECT),
            (ISSUER + "?x", SUBJECT),
            (ISSUER + "\\x", SUBJECT),
            (ISSUER + "x" * 256, SUBJECT),
            (ISSUER + "é", SUBJECT),
            (ISSUER, ""),
            (ISSUER, "x" * 257),
            (ISSUER, "x y"),
            (ISSUER, "nonasciié"),
            (ISSUER, "trailing\n"),
        ):
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(INSERT, (*pair, "Demo"))
        assert conn.execute(
            INSERT, (ISSUER.ljust(256, "x"), "x" * 256, "Demo")
        ).fetchone() == (False,)


def test_no_reassignment_or_recycling_while_inactive(server, bindings):
    with server.connect(bindings) as conn:
        for statement in (
            "UPDATE auth_identity_bindings SET principal='Other' WHERE principal='Demo'",
            "UPDATE auth_identity_bindings SET subject='New' WHERE principal='Demo'",
            "UPDATE auth_identity_bindings SET issuer='https://new.invalid' WHERE principal='Demo'",
            "DELETE FROM auth_identity_bindings WHERE principal='Demo'",
            "TRUNCATE auth_identity_bindings",
        ):
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(statement)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                """
                INSERT INTO auth_identity_bindings VALUES (%s, %s, 'Other', true)
                ON CONFLICT (issuer, subject) DO UPDATE SET principal=EXCLUDED.principal
            """,
                PAIR,
            )
        assert conn.execute(
            "SELECT principal, active FROM auth_identity_bindings WHERE issuer=%s AND subject=%s",
            PAIR,
        ).fetchone() == ("Demo", False)


def test_exact_resolution_revocation_and_rollback(server, bindings):
    async def scenario():
        engine = server.engine(bindings)
        reader = PostgresBindingReader(async_sessionmaker(engine))
        binding = IdentityBinding(
            issuer=ISSUER, subject=SUBJECT, principal="Demo", active=True
        )
        try:
            with server.connect(bindings) as writer:
                assert await reader(*PAIR) is None
                for pair in ((ISSUER.lower(), SUBJECT), (ISSUER, SUBJECT.lower())):
                    writer.execute(INSERT, (*pair, "Other"))
                writer.execute(
                    "UPDATE auth_identity_bindings SET active=true WHERE subject <> 'Separate'"
                )
                for pair in ((ISSUER.lower(), SUBJECT), (ISSUER, SUBJECT.lower())):
                    assert await reader(*pair) == IdentityBinding(
                        issuer=pair[0], subject=pair[1], principal="Other", active=True
                    )
                assert await reader(ISSUER.lower(), SUBJECT.lower()) is None
                assert await reader(*PAIR) == binding
                for statement in (
                    "UPDATE auth_identity_bindings SET active=%s WHERE principal='Demo'",
                    "UPDATE auth_identities SET active=%s WHERE principal='Demo'",
                ):
                    with writer.transaction(force_rollback=True):
                        writer.execute(statement, (False,))
                        assert await reader(*PAIR) == binding
                    assert await reader(*PAIR) == binding
                    writer.execute(statement, (False,))
                    assert await reader(*PAIR) is None
                    writer.execute(statement, (True,))
                    assert await reader(*PAIR) == binding
        finally:
            await engine.dispose()

    asyncio.run(scenario())
