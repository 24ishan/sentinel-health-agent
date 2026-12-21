"""Separately authorized PG17 only. Migration 005 runs on fresh fixture databases."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import psycopg
import pytest
from psycopg import sql
from sqlalchemy.ext.asyncio import async_sessionmaker

import test_alert_migration as migration

with patch("dotenv.load_dotenv"):
    from app.backend.authorization.contracts import (
        EstablishedIdentity,
        Failure,
        Selection,
    )
    from app.backend.authorization.postgres import PostgresSnapshotReader
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.contracts import Scope, Tool


server = migration.server
pytestmark = migration.pytestmark
DDL = (
    Path(__file__).resolve().parents[2] / "migrations/005_authorization.sql"
).read_text()
SUBJECT = EstablishedIdentity(principal="Demo")
TARGET = Selection(organization="East", patient="Alpha")
POLICY = {"viewer": frozenset({Tool.PROFILE}), "monitor": frozenset({Tool.ALERTS})}
TABLES = (
    "auth_identities",
    "auth_organizations",
    "auth_memberships",
    "auth_patient_owners",
    "auth_patient_grants",
)
SEED = """
    INSERT INTO public.auth_identities (principal, active) VALUES ('Demo', true), ('Other', true);
    INSERT INTO public.auth_organizations (organization, active) VALUES ('East', true), ('West', true);
    INSERT INTO public.auth_memberships (organization, principal, role_name, active)
        VALUES ('East', 'Demo', 'viewer', true), ('West', 'Other', 'monitor', true);
    INSERT INTO public.auth_patient_owners (patient, organization, active)
        VALUES ('Alpha', 'East', true), ('Beta', 'West', true);
    INSERT INTO public.auth_patient_grants (organization, principal, patient, active)
        VALUES ('East', 'Demo', 'Alpha', true);
"""


@pytest.fixture
def database(server):
    name = server.new_database()
    with server.connect(name) as conn:
        conn.execute("CREATE TABLE unrelated (id text PRIMARY KEY, marker integer)")
        conn.execute("INSERT INTO unrelated VALUES ('Alpha',1),('Beta',2)")
        snapshot = "SELECT id, marker, xmin::text FROM unrelated ORDER BY id"
        before = conn.execute(snapshot).fetchall()
        conn.execute(DDL)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        conn.execute(SEED)
        yield name
        assert conn.execute(snapshot).fetchall() == before


@asynccontextmanager
async def reader_for(server, database):
    engine = server.engine(database)
    try:
        async with asyncio.timeout(15):
            yield PostgresSnapshotReader(async_sessionmaker(engine))
    finally:
        await engine.dispose()


def test_migration_rollback(server):
    name = server.new_database()
    with server.connect(name) as conn:
        with pytest.raises(psycopg.errors.DivisionByZero):
            conn.execute(DDL.replace("COMMIT;", "SELECT 1/0; COMMIT;"))
        conn.execute("ROLLBACK")
        for table in TABLES:
            assert conn.execute(
                "SELECT to_regclass(%s)", ("public." + table,)
            ).fetchone() == (None,)
        assert conn.execute(
            "SELECT to_regtype('public.auth_identifier')"
        ).fetchone() == (None,)
        conn.execute(DDL)


def test_constraints_and_isolation(server, database):
    with server.connect(database) as conn:
        for statement in (
            "INSERT INTO auth_identities VALUES ('Demo')",
            "INSERT INTO auth_organizations VALUES ('East')",
            "INSERT INTO auth_memberships VALUES ('East','Demo','monitor')",
            "INSERT INTO auth_patient_owners VALUES ('Alpha','West')",
            "INSERT INTO auth_patient_grants VALUES ('East','Demo','Alpha')",
        ):
            with pytest.raises(psycopg.errors.UniqueViolation):
                conn.execute(statement)

        for statement in (
            "INSERT INTO auth_memberships VALUES ('Unknown','Demo','viewer')",
            "INSERT INTO auth_memberships VALUES ('East','Unknown','viewer')",
            "INSERT INTO auth_patient_grants VALUES ('East','Other','Alpha')",
            "INSERT INTO auth_patient_grants VALUES ('East','Demo','Beta')",
            "INSERT INTO auth_patient_grants VALUES ('East','Demo','Unowned')",
            "DELETE FROM auth_memberships WHERE principal='Demo'",
            "DELETE FROM auth_patient_owners WHERE patient='Alpha'",
            "DELETE FROM auth_organizations WHERE organization='East'",
            "DELETE FROM auth_identities WHERE principal='Demo'",
        ):
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                conn.execute(statement)
        for invalid in ("", "bad id", "x" * 129):
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(
                    "INSERT INTO auth_identities (principal) VALUES (%s)", (invalid,)
                )


def test_inactive_defaults_and_case_sensitive_keys(server, database):
    with server.connect(database) as conn:
        for statement in (
            "INSERT INTO auth_identities VALUES ('demo')",
            "INSERT INTO auth_organizations VALUES ('east')",
            "INSERT INTO auth_memberships VALUES ('east','demo','viewer')",
            "INSERT INTO auth_patient_owners VALUES ('alpha','east')",
            "INSERT INTO auth_patient_grants VALUES ('east','demo','alpha')",
        ):
            assert conn.execute(statement + " RETURNING active").fetchone() == (False,)

    async def scenario():
        async with reader_for(server, database) as reader:
            assert await reader(EstablishedIdentity(principal="demo"), TARGET) is None
            assert (
                await reader(SUBJECT, Selection(organization="east", patient="Alpha"))
                is None
            )
            assert (
                await reader(SUBJECT, Selection(organization="East", patient="alpha"))
                is None
            )
            assert (
                await reader(SUBJECT, Selection(organization="West", patient="Beta"))
                is None
            )
            assert (
                await reader(
                    EstablishedIdentity(principal="Other"),
                    Selection(organization="West", patient="Beta"),
                )
                is None
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("table", TABLES)
def test_authorization_and_revocation(server, database, table):
    async def scenario():
        async with reader_for(server, database) as reader:
            service = AuthorizationService(reader, POLICY)

            async def decide():
                return await service.authorize(SUBJECT, selectors=TARGET.model_dump())

            granted = await decide()
            assert granted == Scope(
                principal="Demo", **TARGET.model_dump(), permissions=POLICY["viewer"]
            )
            with server.connect(database) as writer:
                statement = sql.SQL("UPDATE public.{} SET active=%s").format(
                    sql.Identifier(table)
                )
                writer.execute(statement, (False,))
                assert await reader(SUBJECT, TARGET) is None
                assert await decide() is Failure.DENIED
                writer.execute(statement, (True,))
                assert await decide() == granted

    asyncio.run(scenario())


def test_concurrent_writer_visibility_and_rollback(server, database):
    async def scenario():
        async with reader_for(server, database) as reader:
            before = await reader(SUBJECT, TARGET)
            assert before.membership.role == "viewer"
            with server.connect(database) as writer:
                change = "UPDATE auth_memberships SET role_name='monitor' WHERE principal='Demo'"
                revoke = (
                    "UPDATE auth_patient_grants SET active=false WHERE principal='Demo'"
                )
                with writer.transaction(force_rollback=True):
                    writer.execute(change)
                    writer.execute(revoke)
                    assert await reader(SUBJECT, TARGET) == before
                assert await reader(SUBJECT, TARGET) == before
                # No committed version grants the monitor role until explicit regrant.
                with writer.transaction():
                    writer.execute(change)
                    assert await reader(SUBJECT, TARGET) == before
                    writer.execute(revoke)
                    assert await reader(SUBJECT, TARGET) == before
                assert await reader(SUBJECT, TARGET) is None
                writer.execute(
                    "UPDATE auth_patient_grants SET active=true WHERE principal='Demo'"
                )
                after = await reader(SUBJECT, TARGET)
                assert (
                    after.membership.role == "monitor" and after.grant == before.grant
                )

    asyncio.run(scenario())
