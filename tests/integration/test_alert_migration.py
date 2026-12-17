"""Opt in with SENTINEL_TEST_PG17=1. Uses only a disposable local Docker instance."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

pytestmark = pytest.mark.skipif(
    os.getenv("SENTINEL_TEST_PG17") != "1",
    reason="Set SENTINEL_TEST_PG17=1 to run disposable PostgreSQL tests",
)
IMAGE = "pgvector/pgvector:pg17"
MIGRATION = (
    Path(__file__).resolve().parents[2] / "migrations/001_clinical_alert_enrichment.sql"
).read_text()
EVENT_TIME = datetime(
    2025, 6, 2, 14, 5, 7, 123456, tzinfo=timezone(timedelta(hours=5, minutes=30))
)

LEGACY = r"""
CREATE TABLE public.clinical_alerts (
    id serial PRIMARY KEY,
    patient_id varchar,
    heart_rate integer,
    status varchar,
    ai_advice text,
    timestamp timestamp without time zone
);
CREATE INDEX ix_clinical_alerts_id ON public.clinical_alerts (id);
INSERT INTO public.clinical_alerts (patient_id, heart_rate, status, ai_advice, timestamp)
VALUES
    ('synthetic-a', 130, 'CRITICAL', 'sample', '2020-12-01 01:02:03.123456'),
    ('synthetic-b', 105, 'WARNING', NULL, '2021-03-02 23:59:59'),
    ('synthetic-a', 108, 'WARNING', '', '2022-04-05 00:00:00'),
    ('synthetic-c', 140, 'CRITICAL', E' \t\n', '2023-10-01 12:34:56');
"""
ORIGINAL = "id, patient_id, heart_rate, status, ai_advice, timestamp"


def docker(*args, env=None):
    return subprocess.run(
        ["docker", *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=45,
    ).stdout.strip()


@dataclass(frozen=True)
class TestServer:
    __test__ = False
    port: int
    user: str
    password: str = field(repr=False)

    def connect(self, db):
        # No DSN, application settings, implicit host, or default database.
        conn = psycopg.connect(
            host="127.0.0.1",
            hostaddr="127.0.0.1",
            port=self.port,
            user=self.user,
            password=self.password,
            dbname=db,
            autocommit=True,
            connect_timeout=2,
            sslmode="disable",
            options="-c statement_timeout=15000",
        )
        if conn.execute("SELECT current_database(), current_user").fetchone() != (
            db,
            self.user,
        ):
            conn.close()
            raise RuntimeError("Unexpected test server identity")
        return conn

    def new_database(self):
        db = "case_" + uuid4().hex
        with self.connect(self.user) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
        return db

    def engine(self, db):
        url = URL.create(
            "postgresql+asyncpg",
            username=self.user,
            password=self.password,
            host="127.0.0.1",
            port=self.port,
            database=db,
        )
        return create_async_engine(
            url, connect_args={"timeout": 5, "command_timeout": 15, "ssl": False}
        )


@pytest.fixture(scope="module")
def server():
    token = uuid4().hex
    name = "alert-test-" + token
    label = "sentinel.alert-test=" + token
    user = "test_" + token
    password = secrets.token_hex(24)
    query = (
        "ps",
        "-aq",
        "--no-trunc",
        "--filter",
        "label=" + label,
        "--filter",
        f"name=^/{name}$",
    )
    cid = None
    try:
        # Pass the generated password by name, never in command arguments or output.
        cid = docker(
            "run",
            "--detach",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--label",
            label,
            "--tmpfs",
            "/var/lib/postgresql/data:rw,size=512m",
            "--publish",
            "127.0.0.1::5432",
            "--env",
            "POSTGRES_USER=" + user,
            "--env",
            "POSTGRES_DB=" + user,
            "--env",
            "POSTGRES_PASSWORD",
            IMAGE,
            env={**os.environ, "POSTGRES_PASSWORD": password},
        )
        if docker(*query) != cid or not cid:
            raise RuntimeError("Disposable container ownership mismatch")
        mounts = json.loads(docker("inspect", "--format", "{{json .Mounts}}", cid))
        tmpfs = json.loads(
            docker("inspect", "--format", "{{json .HostConfig.Tmpfs}}", cid)
        )
        data = "/var/lib/postgresql/data"
        if tmpfs != {data: "rw,size=512m"} or any(
            mount["Type"] != "tmpfs" or mount["Destination"] != data for mount in mounts
        ):
            raise RuntimeError("Unexpected disposable PostgreSQL storage")
        host, port = docker("port", cid, "5432/tcp").split(":")
        if host != "127.0.0.1" or not 1024 <= int(port) <= 65535 or int(port) == 5432:
            raise RuntimeError("Unsafe PostgreSQL test port mapping")
        print(f"Verified {name} {host}:{port} tmpfs only, admin database {user}")
        pg = TestServer(int(port), user, password)
        deadline = time.monotonic() + 40
        while True:
            try:
                with pg.connect(user) as conn:
                    assert conn.info.server_version // 10000 == 17
                    print(
                        "Disposable PostgreSQL",
                        conn.execute("SHOW server_version").fetchone()[0],
                    )
                break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    pytest.fail(
                        "Disposable PostgreSQL was not ready within the deadline"
                    )
                time.sleep(0.3)
        yield pg
    finally:
        # Also handle failure between Docker creating the container and returning its ID.
        owned = docker(*query)
        if owned:
            if len(owned.splitlines()) != 1 or (cid and owned != cid):
                raise RuntimeError("Cannot verify disposable container for cleanup")
            docker("rm", "--force", owned)
        assert not docker(*query), "Disposable container still exists"
        print("Disposable container and tmpfs cleanup verified")


@pytest.fixture(scope="module")
def models():
    tables = SimpleNamespace(
        POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        POSTGRES_PATIENTS_TABLE="patients",
        POSTGRES_MEDICAL_HISTORY_TABLE="medical_history",
    )
    # Restore only the config entry. Restoring all of sys.modules can unload asyncpg.
    with patch("dotenv.load_dotenv"), pytest.MonkeyPatch.context() as isolated:
        isolated.setitem(sys.modules, "app.utils.config", tables)
        from app.backend import models

        yield models


@pytest.fixture(scope="module")
def migrated(server):
    db = server.new_database()
    with server.connect(db) as conn:
        conn.execute(LEGACY)
        # The actual file owns BEGIN/COMMIT. Never wrap it in a test transaction.
        conn.execute(MIGRATION)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    return db


@pytest.fixture
def connection(server, migrated):
    with server.connect(migrated) as conn, conn.transaction(force_rollback=True):
        yield conn


def schema(conn):
    columns = conn.execute("""
        SELECT column_name, data_type, character_maximum_length, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'clinical_alerts'
        ORDER BY ordinal_position
    """).fetchall()
    constraints = conn.execute("""
        SELECT conname, pg_get_constraintdef(oid)
        FROM pg_constraint WHERE conrelid = 'public.clinical_alerts'::regclass
    """).fetchall()
    indexes = conn.execute("""
        SELECT indexname, indexdef FROM pg_indexes
        WHERE schemaname = 'public' AND tablename = 'clinical_alerts'
    """).fetchall()
    return ({c[0]: c[1:] for c in columns}, dict(constraints), dict(indexes))


def test_preserves_every_legacy_value(server):
    with server.connect(server.new_database()) as conn:
        conn.execute(LEGACY)
        before = conn.execute("SELECT * FROM clinical_alerts ORDER BY id").fetchall()
        old_schema = schema(conn)
        conn.execute(MIGRATION)
        rows = conn.execute(
            f"SELECT {ORIGINAL} FROM clinical_alerts ORDER BY id"
        ).fetchall()
        assert rows == before
        for old, new in zip(old_schema, schema(conn), strict=True):
            assert old.items() <= new.items()
        defaults = conn.execute("""
            SELECT event_id, event_timestamp, enrichment_status, enrichment_attempts,
                   next_retry_at, lease_expires_at, lease_token, last_error_code, enriched_at
            FROM clinical_alerts
        """).fetchall()
        assert defaults == [
            (None, None, "LEGACY", 0, None, None, None, None, None)
        ] * len(before)


def test_multiple_legacy_inserts(connection):
    rows = connection.execute("""
        INSERT INTO clinical_alerts (status) VALUES ('CRITICAL'), ('WARNING')
        RETURNING event_id, event_timestamp, enrichment_status, enrichment_attempts
    """).fetchall()
    assert rows == [(None, None, "LEGACY", 0)] * 2


def insert_event(conn, state, **fields):
    values = dict(
        event_id=uuid4(),
        event_timestamp=EVENT_TIME,
        status="CRITICAL",
        enrichment_status=state,
    )
    values.update(fields)
    statement = sql.SQL(
        "INSERT INTO clinical_alerts ({}) VALUES ({}) RETURNING id"
    ).format(
        sql.SQL(", ").join(map(sql.Identifier, values)),
        sql.SQL(", ").join(sql.Placeholder() for _ in values),
    )
    return conn.execute(statement, tuple(values.values())).fetchone()[0]


def test_unique_event(connection):
    event = uuid4()
    insert_event(connection, "PENDING", event_id=event)
    with (
        pytest.raises(psycopg.errors.UniqueViolation) as error,
        connection.transaction(),
    ):
        insert_event(connection, "PENDING", event_id=event)
    assert error.value.diag.constraint_name == "uq_clinical_alerts_event_id"


@pytest.mark.parametrize(
    ("state", "fields", "constraint"),
    [
        ("PENDING", {"event_id": None}, "event_identity"),
        ("PENDING", {"event_timestamp": None}, "event_identity"),
        ("INVALID", {}, "enrichment_status"),
        ("PENDING", {"enrichment_attempts": -1}, "enrichment_attempts"),
        ("PROCESSING", {"lease_expires_at": EVENT_TIME}, "lease"),
        ("PROCESSING", {"lease_token": uuid4()}, "lease"),
        ("PROCESSING", {}, "lease"),
        ("PENDING", {"lease_token": uuid4()}, "lease"),
        ("FAILED", {"lease_expires_at": EVENT_TIME}, "lease"),
        ("LEGACY", {"lease_token": uuid4(), "lease_expires_at": EVENT_TIME}, "lease"),
        ("RETRY_PENDING", {}, "retry_schedule"),
        ("PENDING", {"next_retry_at": EVENT_TIME}, "retry_schedule"),
        ("COMPLETED", {"ai_advice": "sample"}, "completed"),
        *(
            ("COMPLETED", {"enriched_at": EVENT_TIME, "ai_advice": advice}, "completed")
            for advice in (None, "", "   ", "\t\n", " \r\n\t ")
        ),
    ],
)
def test_invalid_rows(connection, state, fields, constraint):
    with (
        pytest.raises(psycopg.errors.CheckViolation) as error,
        connection.transaction(),
    ):
        insert_event(connection, state, **fields)
    assert error.value.diag.constraint_name == "ck_clinical_alerts_" + constraint


def test_workflow_updates(connection):
    key = insert_event(connection, "PENDING")
    for state in ("RETRY_PENDING", "COMPLETED"):
        token = uuid4()
        lease = connection.execute(
            """
            UPDATE clinical_alerts SET enrichment_status='PROCESSING', next_retry_at=NULL,
                lease_token=%s, lease_expires_at=%s, enrichment_attempts=enrichment_attempts+1
            WHERE id=%s RETURNING lease_token, lease_expires_at
        """,
            (token, EVENT_TIME, key),
        ).fetchone()
        assert lease == (token, EVENT_TIME)
        retry = state == "RETRY_PENDING"
        row = connection.execute(
            """
            UPDATE clinical_alerts SET enrichment_status=%s, lease_token=NULL, lease_expires_at=NULL,
                next_retry_at=%s, ai_advice=%s, enriched_at=%s
            WHERE id=%s RETURNING status, enrichment_status, enrichment_attempts
        """,
            (
                state,
                EVENT_TIME if retry else None,
                None if retry else "sample",
                None if retry else EVENT_TIME,
                key,
            ),
        ).fetchone()
        assert row == ("CRITICAL", state, 1 if retry else 2)


def test_failed_preserves_severity(connection):
    key = insert_event(
        connection, "PROCESSING", lease_token=uuid4(), lease_expires_at=EVENT_TIME
    )
    row = connection.execute(
        """
        UPDATE clinical_alerts SET enrichment_status='FAILED', lease_token=NULL,
            lease_expires_at=NULL, last_error_code='TEST_FAILURE'
        WHERE id=%s RETURNING status, enrichment_status, ai_advice
    """,
        (key,),
    ).fetchone()
    assert row == ("CRITICAL", "FAILED", None)


def test_old_writer_commit_and_timestamp(server, migrated, models):
    async def run():
        engine = server.engine(migrated)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                row = models.ClinicalAlert(
                    patient_id="synthetic-old",
                    heart_rate=115,
                    status="WARNING",
                    ai_advice="sample",
                )
                session.add(row)
                await session.commit()
                original = row.timestamp
                key = row.id
            async with AsyncSession(engine) as session:
                saved = await session.get(models.ClinicalAlert, key)
                assert (
                    saved.enrichment_status == "LEGACY"
                    and saved.enrichment_attempts == 0
                )
                assert saved.event_id is saved.event_timestamp is None
                assert saved.ai_advice == "sample"
                # The legacy table stores wall time. Check the actual driver result,
                # including tzinfo, under the disposable server's default UTC timezone.
                assert original.utcoffset() == timedelta(0)
                assert saved.timestamp.tzinfo is None
                assert saved.timestamp == original.replace(tzinfo=None)
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_pending_orm_round_trip(server, migrated, models):
    async def run():
        engine = server.engine(migrated)
        event = uuid4()
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                row = models.ClinicalAlert(
                    patient_id="synthetic-new",
                    heart_rate=125,
                    status="CRITICAL",
                    event_id=event,
                    event_timestamp=EVENT_TIME,
                    enrichment_status="PENDING",
                    ai_advice=None,
                )
                session.add(row)
                await session.commit()
                key = row.id
            async with AsyncSession(engine) as session:
                saved = await session.get(models.ClinicalAlert, key)
                assert saved.event_id == event and saved.event_timestamp == EVENT_TIME
                assert saved.event_timestamp.utcoffset() == timedelta(0)
                assert saved.ai_advice is None and saved.enrichment_attempts == 0
                assert saved.enrichment_status == "PENDING"
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_fresh_matches_migrated_workflow(server, migrated, models):
    fresh = server.new_database()

    async def create():
        engine = server.engine(fresh)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(models.Base.metadata.create_all)
        finally:
            await engine.dispose()

    asyncio.run(create())
    with server.connect(migrated) as conn, server.connect(fresh) as other:
        columns, constraints, indexes = schema(conn)
        new_columns, new_constraints, new_indexes = schema(other)

    workflow = set(columns) - set(ORIGINAL.split(", "))
    assert workflow == {
        "event_id",
        "event_timestamp",
        "enrichment_status",
        "enrichment_attempts",
        "next_retry_at",
        "lease_expires_at",
        "lease_token",
        "last_error_code",
        "enriched_at",
    }
    assert set(columns) == set(new_columns)
    for name in workflow:
        assert columns[name] == new_columns[name]
    assert columns["enrichment_status"][2:] == ("NO", "'LEGACY'::character varying")
    assert columns["enrichment_attempts"][2:] == ("NO", "0")
    assert set(constraints) == {
        "clinical_alerts_pkey",
        "uq_clinical_alerts_event_id",
        "ck_clinical_alerts_enrichment_status",
        "ck_clinical_alerts_event_identity",
        "ck_clinical_alerts_enrichment_attempts",
        "ck_clinical_alerts_lease",
        "ck_clinical_alerts_retry_schedule",
        "ck_clinical_alerts_completed",
    }
    assert constraints.items() <= new_constraints.items()
    assert indexes == new_indexes
    assert set(indexes) == {
        "clinical_alerts_pkey",
        "ix_clinical_alerts_id",
        "uq_clinical_alerts_event_id",
        "ix_clinical_alerts_pending",
        "ix_clinical_alerts_retry_due",
        "ix_clinical_alerts_expired_lease",
    }
    for suffix, state in (
        ("pending", "PENDING"),
        ("retry_due", "RETRY_PENDING"),
        ("expired_lease", "PROCESSING"),
    ):
        definition = indexes["ix_clinical_alerts_" + suffix]
        assert " WHERE " in definition and f"'{state}'" in definition
    # Preserve the three known baseline differences, independently of the queue.
    assert columns["timestamp"][0] == "timestamp without time zone"
    assert new_columns["timestamp"][0] == "timestamp with time zone"
    assert set(new_constraints) - set(constraints) == {
        "clinical_alerts_patient_id_fkey",
        "clinical_alerts_status_check",
    }


def snapshot(conn):
    return schema(conn), conn.execute(
        "SELECT * FROM clinical_alerts ORDER BY id"
    ).fetchall()


@pytest.mark.parametrize(
    ("setup", "expected", "message"),
    [
        (
            "ALTER TABLE clinical_alerts ALTER COLUMN heart_rate TYPE bigint",
            psycopg.errors.RaiseException,
            "Unexpected clinical_alerts baseline",
        ),
        (
            "ALTER TABLE clinical_alerts DROP CONSTRAINT clinical_alerts_pkey",
            psycopg.errors.RaiseException,
            "Unexpected clinical_alerts baseline",
        ),
        (MIGRATION, psycopg.errors.DuplicateColumn, "event_id"),
        # Occupy the last index name. The ALTER and first two indexes must succeed
        # before PostgreSQL encounters this conflict, and none may survive rollback.
        (
            "CREATE INDEX ix_clinical_alerts_expired_lease ON clinical_alerts (heart_rate)",
            psycopg.errors.DuplicateTable,
            "ix_clinical_alerts_expired_lease",
        ),
    ],
    ids=["incompatible-type", "missing-pk", "repeat", "late-index-conflict"],
)
def test_failed_migration_rolls_back(server, setup, expected, message):
    db = server.new_database()
    with server.connect(db) as conn:
        conn.execute(LEGACY)
        conn.execute(setup)
        before = snapshot(conn)
        with pytest.raises(expected, match=message) as error:
            conn.execute(MIGRATION)
        if expected is psycopg.errors.DuplicateTable:
            assert (
                "CREATE INDEX ix_clinical_alerts_expired_lease"
                in error.value.diag.context
            )
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.INERROR
        conn.execute("ROLLBACK")
    with server.connect(db) as observer:
        assert snapshot(observer) == before


def test_lock_timeout(server):
    db = server.new_database()
    with server.connect(db) as conn, server.connect(db) as blocker:
        conn.execute(LEGACY)
        before = snapshot(conn)
        with blocker.transaction():
            blocker.execute("LOCK TABLE clinical_alerts IN ACCESS SHARE MODE")
            start = time.monotonic()
            with pytest.raises(psycopg.errors.LockNotAvailable, match="lock timeout"):
                conn.execute(MIGRATION)
            elapsed = time.monotonic() - start
            print(f"Lock timeout after {elapsed:.2f}s")
            assert 4.5 <= elapsed < 15
            conn.execute("ROLLBACK")
        assert snapshot(conn) == before
