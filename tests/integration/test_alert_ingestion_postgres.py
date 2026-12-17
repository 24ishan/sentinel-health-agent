"""Real ingestion transactions against the opt-in disposable PG17 fixture."""

import asyncio
from datetime import timedelta, timezone
from uuid import UUID, uuid4

import pytest
from psycopg.rows import dict_row
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_alert_migration import EVENT_TIME, LEGACY, MIGRATION
import test_alert_migration as migration

models = migration.models
server = migration.server
pytestmark = migration.pytestmark


@pytest.fixture(scope="module", params=["fresh", "migrated"])
def database(request, server, models):
    db = server.new_database()
    if request.param == "migrated":
        with server.connect(db) as conn:
            conn.execute(LEGACY)
            conn.execute(MIGRATION)

    async def setup():
        engine = server.engine(db)
        try:
            async with engine.begin() as conn:
                if request.param == "fresh":
                    await conn.run_sync(models.Base.metadata.create_all)
                else:
                    # Leave the migrated alert table and its missing FK intact.
                    await conn.run_sync(models.Patient.__table__.create)
                await conn.execute(
                    models.Patient.__table__.insert(),
                    [
                        {"id": name, "full_name": name}
                        for name in ("patient-a", "patient-b")
                    ],
                )
        finally:
            await engine.dispose()

    asyncio.run(setup())
    return db


@pytest.fixture
def reading():
    return dict(
        event_id=str(uuid4()),
        patient_id="patient-a",
        heart_rate=110,
        status="WARNING",
        timestamp=EVENT_TIME.isoformat(),
    )


@pytest.fixture
def rows(server, database):
    # Independent autocommit observer. Keep all historical and prior test rows.
    with server.connect(database) as conn:
        baseline, last_id = conn.execute(
            "SELECT count(*), coalesce(max(id), 0) FROM clinical_alerts"
        ).fetchone()

        def observe(expected):
            count = conn.execute("SELECT count(*) FROM clinical_alerts").fetchone()[0]
            assert count == baseline + expected
            with conn.cursor(row_factory=dict_row) as cursor:
                result = cursor.execute(
                    "SELECT * FROM clinical_alerts WHERE id > %s ORDER BY id",
                    (last_id,),
                ).fetchall()
            assert len(result) == expected
            return result

        yield observe


@pytest.fixture
def run(server, database, models):
    # The models fixture suppresses dotenv and substitutes synthetic table names.
    from app.backend.services.alert_ingestion import ingest_event

    async def execute(events, session_class):
        engine = server.engine(database)
        try:
            factory = async_sessionmaker(
                engine, class_=session_class, expire_on_commit=False
            )
            async with factory.begin() as session:
                assert (
                    await session.scalar(text("SHOW transaction_isolation"))
                    == "read committed"
                )
            return [(await ingest_event(event, factory)).name for event in events]
        finally:
            await engine.dispose()

    def submit(*events, session_class=AsyncSession):
        return asyncio.run(execute(events, session_class))

    return submit


def assert_pending(row, reading):
    assert row["event_id"] == UUID(reading["event_id"])
    assert row["event_timestamp"] == EVENT_TIME
    assert row["event_timestamp"].utcoffset() == timedelta(0)
    assert row["timestamp"] is not None
    for field in ("patient_id", "heart_rate", "status"):
        assert row[field] == reading[field]
    assert row["enrichment_status"] == "PENDING"
    assert row["enrichment_attempts"] == 0
    for field in (
        "ai_advice",
        "next_retry_at",
        "lease_expires_at",
        "lease_token",
        "last_error_code",
        "enriched_at",
    ):
        assert row[field] is None


def test_committed_pending_and_replay(run, reading, rows):
    assert run(reading) == ["INSERTED"]
    (original,) = rows(1)
    assert_pending(original, reading)
    utc = dict(reading, timestamp=EVENT_TIME.astimezone(timezone.utc).isoformat())
    assert run(reading, utc) == ["DUPLICATE", "DUPLICATE"]
    assert rows(1) == [original]


def test_distinct_identity(run, reading, rows):
    other = dict(reading, event_id=str(uuid4()))
    assert run(reading, other) == ["INSERTED", "INSERTED"]
    for row, event in zip(rows(2), (reading, other), strict=True):
        assert_pending(row, event)


def test_conflicts_preserve_original(run, reading, rows):
    assert run(reading) == ["INSERTED"]
    original = rows(1)
    for change in [
        dict(patient_id="patient-b"),
        dict(heart_rate=111),
        dict(status="CRITICAL", heart_rate=130),
        dict(timestamp=(EVENT_TIME + timedelta(microseconds=1)).isoformat()),
    ]:
        assert run(dict(reading, **change)) == ["CONFLICT"]
        assert rows(1) == original


def test_completed_replay(server, database, run, reading, rows):
    assert run(reading) == ["INSERTED"]
    with server.connect(database) as conn:
        assert (
            conn.execute(
                """
            UPDATE clinical_alerts SET enrichment_status='COMPLETED', enrichment_attempts=2,
                ai_advice='synthetic advice', enriched_at=now()
            WHERE event_id=%s
        """,
                (UUID(reading["event_id"]),),
            ).rowcount
            == 1
        )
    completed = rows(1)
    assert run(reading) == ["DUPLICATE"]
    assert rows(1) == completed


def test_no_writes(run, reading, rows):
    assert run(
        dict(reading, patient_id="missing"),
        dict(reading, heart_rate=100),
        dict(reading, heart_rate=80, status="NORMAL"),
    ) == ["INVALID_EVENT", "INVALID_EVENT", "IGNORED_NORMAL"]
    assert rows(0) == []


def test_rollback_after_real_insert(run, reading, rows):
    errors = []

    class FailAfterInsert(AsyncSession):
        async def scalar(self, statement, *args, **kwargs):
            result = await super().scalar(statement, *args, **kwargs)
            if getattr(statement, "is_insert", False):
                assert result is not None
                try:
                    await self.execute(text("SELECT 1 / 0"))
                except DBAPIError as exc:
                    errors.append(exc.orig.sqlstate)
                    raise
            return result

    assert run(reading, session_class=FailAfterInsert) == ["DB_FAILURE"]
    assert errors == ["22012"]
    assert rows(0) == []
    assert run(reading) == ["INSERTED"]
    assert_pending(rows(1)[0], reading)


@pytest.mark.parametrize("conflicting", [False, True], ids=["identical", "conflicting"])
def test_competing_inserts(server, database, models, reading, rows, conflicting):
    from app.backend.services.alert_ingestion import ingest_event

    other = (
        dict(reading, status="CRITICAL", heart_rate=130)
        if conflicting
        else reading.copy()
    )

    async def compete():
        engine = server.engine(database)
        barrier = asyncio.Barrier(2)
        pids = set()
        blocked = []

        class Contender(AsyncSession):
            async def scalar(self, statement, *args, **kwargs):
                if not getattr(statement, "is_insert", False):
                    return await super().scalar(statement, *args, **kwargs)
                pid, level = (
                    await self.execute(
                        text(
                            "SELECT pg_backend_pid(), current_setting('transaction_isolation')"
                        )
                    )
                ).one()
                assert level == "read committed"
                pids.add(pid)
                await barrier.wait()
                result = await super().scalar(statement, *args, **kwargs)
                if result is not None:
                    # Hold the winning insert uncommitted until PostgreSQL itself
                    # reports the other backend waiting on this transaction.
                    (loser,) = pids - {pid}
                    while not await super().scalar(
                        text("SELECT :winner = ANY(pg_blocking_pids(:loser))"),
                        {"winner": pid, "loser": loser},
                    ):
                        await asyncio.sleep(0.01)
                    blocked.append((pid, loser))
                return result

        factory = async_sessionmaker(engine, class_=Contender, expire_on_commit=False)
        try:
            async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                tasks = [
                    group.create_task(ingest_event(event, factory))
                    for event in (reading, other)
                ]
            assert len(pids) == 2 and len(blocked) == 1
            print("Verified READ COMMITTED blocking (winner, waiter):", blocked[0])
            return [task.result().name for task in tasks]
        finally:
            await engine.dispose()

    outcomes = asyncio.run(compete())
    assert sorted(outcomes) == ["CONFLICT" if conflicting else "DUPLICATE", "INSERTED"]
    assert_pending(rows(1)[0], (reading, other)[outcomes.index("INSERTED")])
