"""Explicitly gated PG17 checks or a separate foreground visual session."""

import asyncio
import getpass
import os
import sys
import warnings
from contextlib import asynccontextmanager
from unittest.mock import patch

import psycopg
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import test_identity_bindings_postgres as pg

with patch("dotenv.load_dotenv"):
    from app.backend import staff_onboarding as staff
    from app.backend.authentication.postgres import PostgresBindingReader
    from app.backend.authentication.service import AuthenticationService
    from app.backend.authorization.contracts import EstablishedIdentity, Failure
    from app.backend.authorization.postgres import PostgresSnapshotReader
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.contracts import Tool
    from tests import staff_demo as demo
    from tests.staff_setup import bootstrap, credential, verifier
    from tests.unit.test_authentication import key as key


server = pg.server
pytestmark = pg.pytestmark
MODE = os.getenv("SENTINEL_STAFF_MODE")
VERIFY = pytest.mark.skipif(
    MODE != "verify", reason="Requires staff verification approval"
)
BODY = dict(organization=staff.ORGANIZATION, subject="staff-one", role="viewer")


@asynccontextmanager
async def fresh(server):
    name = server.new_database()
    with server.connect(name) as conn:
        conn.execute(pg.authorization.DDL)
        conn.execute(pg.DDL)
        engine = server.engine(name)
        try:
            sessions = async_sessionmaker(engine)
            await bootstrap(sessions)
            yield sessions, engine, conn
        finally:
            await engine.dispose()


def headers(key, subject=staff.ADMIN_SUBJECT):
    return {"Authorization": "Bearer " + credential(key, subject)}


def counts(conn):
    return conn.execute("""SELECT (SELECT count(*) FROM auth_identities),
        (SELECT count(*) FROM auth_memberships), (SELECT count(*) FROM auth_identity_bindings),
        (SELECT count(*) FROM auth_patient_grants), (SELECT count(*) FROM auth_patient_owners)""").fetchone()


@VERIFY
def test_competing_writes_and_staff_access(server, key):
    async def scenario():
        async with fresh(server) as (sessions, engine, conn):
            barrier = asyncio.Barrier(2)

            class ConcurrentSession(AsyncSession):
                async def scalar(self, statement, *args, **kwargs):
                    result = await super().scalar(statement, *args, **kwargs)
                    if statement is staff._ADMIN:
                        await barrier.wait()
                    return result

            api = staff.create_api(
                async_sessionmaker(engine, class_=ConcurrentSession), verifier(key)
            )
            async with AsyncClient(
                transport=ASGITransport(app=api), base_url=demo.ORIGIN
            ) as c:
                results = await asyncio.gather(
                    *(
                        c.post("/staff", json=BODY, headers=headers(key))
                        for _ in range(2)
                    )
                )
                assert sorted(r.status_code for r in results) == [201, 409]
                assert counts(conn) == (2, 2, 2, 0, 0)
                assert conn.execute(
                    "SELECT organization,role_name,active FROM auth_memberships WHERE principal='TrainingOne'"
                ).fetchall() == [(staff.ORGANIZATION, "viewer", True)]
                auth = AuthenticationService(
                    verifier(key), PostgresBindingReader(sessions)
                )
                actor = await auth.authenticate(credential(key, "staff-one"))
                assert actor == EstablishedIdentity(principal="TrainingOne")
                policy = AuthorizationService(
                    PostgresSnapshotReader(sessions),
                    {"viewer": frozenset({Tool.PROFILE})},
                )
                assert (
                    await policy.authorize(
                        actor,
                        selectors=dict(
                            organization=staff.ORGANIZATION, patient="Synthetic"
                        ),
                    )
                    is Failure.DENIED
                )
                denied = await c.post(
                    "/staff",
                    json=dict(BODY, subject="staff-two"),
                    headers=headers(key, "staff-one"),
                )
                assert denied.status_code == 403
                assert counts(conn) == (2, 2, 2, 0, 0)

    asyncio.run(scenario())


@VERIFY
def test_held_locks_rollback_and_revocation(server, key):
    async def scenario():
        async with fresh(server) as (_, engine, conn):
            conn.execute(
                "INSERT INTO auth_identity_bindings VALUES (%s,'staff-one',%s,false)",
                (staff.ISSUER, staff.ADMIN),
            )
            locked = []

            class ObserveLocks(AsyncSession):
                async def execute(self, statement, *args, **kwargs):
                    if statement is staff._INSERTS[-1]:
                        for table in (
                            "auth_identity_bindings",
                            "auth_identities",
                            "auth_organizations",
                            "auth_memberships",
                        ):
                            with pytest.raises(psycopg.errors.LockNotAvailable):
                                conn.execute(
                                    f"SELECT * FROM public.{table} FOR NO KEY UPDATE NOWAIT"
                                )
                            locked.append(table)
                    return await super().execute(statement, *args, **kwargs)

            api = staff.create_api(
                async_sessionmaker(engine, class_=ObserveLocks), verifier(key)
            )
            async with AsyncClient(
                transport=ASGITransport(app=api), base_url=demo.ORIGIN
            ) as c:
                auth = headers(key)
                assert (
                    await c.post("/staff", json=BODY, headers=auth)
                ).status_code == 409
                assert len(locked) == 4 and counts(conn) == (1, 1, 2, 0, 0)
                assert conn.execute(
                    "SELECT principal,active FROM auth_identity_bindings WHERE subject='staff-one'"
                ).fetchone() == (staff.ADMIN, False)
                conn.execute("UPDATE auth_memberships SET active=false")
                assert (
                    await c.post("/staff", json=BODY, headers=auth)
                ).status_code == 403
                conn.execute("UPDATE auth_identity_bindings SET active=false")
                assert (
                    await c.post("/staff", json=BODY, headers=auth)
                ).status_code == 401
                assert counts(conn) == (1, 1, 2, 0, 0)

    asyncio.run(scenario())


@pytest.mark.skipif(
    MODE != "visual", reason="Requires separate foreground visual approval"
)
def test_visual(server, key):
    if not sys.stdin.isatty():
        pytest.fail("Use a foreground terminal with capture disabled")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        phrase = getpass.getpass(
            "Choose a temporary synthetic phrase (16–128 characters): "
        )
    if (
        not 16 <= len(phrase) <= 128
        or not phrase.isascii()
        or not phrase.isprintable()
        or phrase != phrase.strip()
    ):
        pytest.fail("Use 16–128 printable ASCII characters without surrounding spaces")

    async def scenario():
        async with fresh(server) as (sessions, _, conn):
            api = staff.create_api(sessions, verifier(key))
            app = demo.create_ui(api, phrase=phrase.encode(), bearer=credential(key))
            await demo.serve(app)
            assert counts(conn)[-2:] == (0, 0)

    try:
        asyncio.run(scenario())
    except KeyboardInterrupt:
        # Uvicorn re-raises the terminal interrupt after graceful shutdown.
        print("Visual session interrupted. Verify fixture cleanup separately.")
        pytest.skip("Operator ended visual verification")
