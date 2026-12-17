"""Opt-in durable rejection checks on the disposable PostgreSQL 17 server."""

import asyncio
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import test_alert_migration as migration

server = migration.server
models = migration.models
pytestmark = migration.pytestmark
MIGRATION_002 = (
    Path(__file__).resolve().parents[2] / "migrations/002_ingestion_rejections.sql"
).read_text()


@pytest.fixture(scope="module")
def service(models):
    from app.backend.services import rejection_persistence

    return rejection_persistence


def schema(conn):
    columns = conn.execute("""
        SELECT column_name, data_type, character_maximum_length, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema='public' AND table_name='ingestion_rejections'
        ORDER BY ordinal_position
    """).fetchall()
    constraints = conn.execute("""
        SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid='public.ingestion_rejections'::regclass ORDER BY conname
    """).fetchall()
    return columns, constraints


@pytest.fixture(scope="module")
def databases(server, models):
    fresh = server.new_database()
    migrated = server.new_database()

    async def create():
        engine = server.engine(fresh)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(models.Base.metadata.create_all)
        finally:
            await engine.dispose()

    asyncio.run(create())
    with server.connect(migrated) as conn:
        conn.execute(migration.LEGACY)
        conn.execute(migration.MIGRATION)
        before = migration.snapshot(conn)
        conn.execute(MIGRATION_002)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert migration.snapshot(conn) == before
    return {"fresh": fresh, "migrated": migrated}


def test_migration_matches_fresh_schema(server, databases):
    with (
        server.connect(databases["fresh"]) as fresh,
        server.connect(databases["migrated"]) as migrated,
    ):
        assert schema(fresh) == schema(migrated)


@pytest.fixture(scope="module", params=["fresh", "migrated"])
def database(databases, request):
    return databases[request.param]


@pytest.fixture
def record(service):
    return dict(
        source_topic="synthetic-" + uuid4().hex,
        source_partition=0,
        source_offset=2**40,
        payload=b"\xffsynthetic-private",
        error_code=service.RejectionCode.INVALID_ENCODING,
    )


@pytest.fixture
def rows(server, database, record):
    with server.connect(database) as conn:

        def observe():
            with conn.cursor(row_factory=dict_row) as cursor:
                return cursor.execute(
                    "SELECT * FROM ingestion_rejections WHERE source_topic=%s ORDER BY id",
                    (record["source_topic"],),
                ).fetchall()

        yield observe


@pytest.fixture
def run(server, database, service):
    async def execute(records, session_class):
        engine = server.engine(database)
        try:
            factory = async_sessionmaker(engine, class_=session_class)
            return [
                await service.persist_rejection(factory, **item) for item in records
            ]
        finally:
            await engine.dispose()

    def submit(*records, session_class=AsyncSession):
        return asyncio.run(execute(records, session_class))

    return submit


def test_committed_replay_and_conflicts(service, record, rows, run):
    outcome = service.RejectionOutcome
    assert run(record) == [outcome.INSERTED]
    (original,) = rows()
    assert original["id"] > 0 and original["rejected_at"].tzinfo is not None
    assert original == dict(
        id=original["id"],
        rejected_at=original["rejected_at"],
        event_id=None,
        source_topic=record["source_topic"],
        source_partition=0,
        source_offset=2**40,
        error_code="INVALID_ENCODING",
        payload_sha256=sha256(record["payload"]).hexdigest(),
    )
    assert run(
        record,
        dict(record, payload=b"different"),
        dict(record, event_id=uuid4()),
        dict(record, error_code=service.RejectionCode.INVALID_EVENT),
    ) == [outcome.DUPLICATE, outcome.CONFLICT, outcome.CONFLICT, outcome.CONFLICT]
    assert rows() == [original]


def test_distinct_positions_and_event_ids(service, record, rows, run):
    record.update(event_id=uuid4(), error_code=service.RejectionCode.EVENT_ID_CONFLICT)
    outcome = service.RejectionOutcome
    assert run(
        record,
        record,
        dict(record, event_id=uuid4()),
        dict(record, source_partition=1),
        dict(record, source_offset=0),
        dict(record, source_topic=record["source_topic"] + "-other"),
    ) == [
        outcome.INSERTED,
        outcome.DUPLICATE,
        outcome.CONFLICT,
        outcome.INSERTED,
        outcome.INSERTED,
        outcome.INSERTED,
    ]
    saved = rows()
    assert len(saved) == 3
    assert all(row["event_id"] == record["event_id"] for row in saved)


def test_code_allowlist_and_digest_constraints(server, database, record, service):
    with server.connect(database) as conn, conn.transaction(force_rollback=True):
        statement = """INSERT INTO ingestion_rejections
            (source_topic,source_partition,source_offset,error_code,payload_sha256)
            VALUES (%s,0,%s,%s,%s)"""
        for offset, code in enumerate(service.RejectionCode):
            conn.execute(
                statement, (record["source_topic"], offset, code.value, "a" * 64)
            )
        for code, digest in [
            ("free text", "a" * 64),
            ("INVALID_EVENT", "z" * 64),
            ("INVALID_EVENT", "a" * 63),
        ]:
            with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute(statement, (record["source_topic"], 100, code, digest))


@pytest.mark.parametrize("cancel", [False, True], ids=["sql-error", "cancel"])
def test_rollback_and_retry(run, rows, record, service, cancel):
    errors = []

    class InterruptInsert(AsyncSession):
        async def scalar(self, statement, *args, **kwargs):
            inserted = await super().scalar(statement, *args, **kwargs)
            assert inserted is not None
            if cancel:
                asyncio.current_task().cancel()
                await asyncio.sleep(0)
            try:
                await self.execute(text("SELECT 1 / 0"))
            except DBAPIError as exc:
                errors.append(exc.orig.sqlstate)
                raise

    if cancel:
        with pytest.raises(asyncio.CancelledError):
            run(record, session_class=InterruptInsert)
    else:
        assert run(record, session_class=InterruptInsert) == [
            service.RejectionOutcome.DB_FAILURE
        ]
        assert errors == ["22012"]
    assert rows() == []
    assert run(record) == [service.RejectionOutcome.INSERTED]
    assert len(rows()) == 1


@pytest.mark.parametrize("conflict", [False, True], ids=["duplicate", "conflict"])
def test_competing_rejections(server, database, service, record, rows, conflict):
    records = [record, dict(record, payload=b"other") if conflict else record.copy()]

    async def compete():
        barrier = asyncio.Barrier(2)
        pids = set()
        blocked = []
        engine = server.engine(database)

        class Contender(AsyncSession):
            async def scalar(self, statement, *args, **kwargs):
                pid, isolation = (
                    await self.execute(
                        text(
                            "SELECT pg_backend_pid(), current_setting('transaction_isolation')"
                        )
                    )
                ).one()
                assert isolation == "read committed"
                pids.add(pid)
                await barrier.wait()
                inserted = await super().scalar(statement, *args, **kwargs)
                if inserted is not None:
                    # Hold the winner open until PostgreSQL confirms a real wait.
                    (waiter,) = pids - {pid}
                    while not await super().scalar(
                        text("SELECT :winner = ANY(pg_blocking_pids(:waiter))"),
                        {"winner": pid, "waiter": waiter},
                    ):
                        await asyncio.sleep(0.01)
                    blocked.append((pid, waiter))
                return inserted

        try:
            factory = async_sessionmaker(engine, class_=Contender)
            async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                tasks = [
                    group.create_task(service.persist_rejection(factory, **item))
                    for item in records
                ]
            assert len(blocked) == 1 and len(pids) == 2
            print("Rejection contention verified (winner, waiter)", blocked[0])
            return [task.result() for task in tasks]
        finally:
            await engine.dispose()

    outcomes = asyncio.run(compete())
    outcome = service.RejectionOutcome
    assert set(outcomes) == {
        outcome.INSERTED,
        outcome.CONFLICT if conflict else outcome.DUPLICATE,
    }
    winner = records[outcomes.index(outcome.INSERTED)]
    (stored,) = rows()
    assert stored["payload_sha256"] == sha256(winner["payload"]).hexdigest()
