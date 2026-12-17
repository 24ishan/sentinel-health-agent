"""PG17 only. Reuse the ingestion suite's verified tmpfs server and both schemas."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
import test_alert_ingestion_postgres as ingestion
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

with patch("dotenv.load_dotenv"):
    from app.backend.services.enrichment_store import (
        ClaimedJob,
        EnrichmentStore,
        ErrorCode,
        Finalization,
        StoreFailure,
    )

server = ingestion.server
models = ingestion.models
database = ingestion.database
reading = ingestion.reading
rows = ingestion.rows
run = ingestion.run
pytestmark = ingestion.pytestmark

LEASE = timedelta(minutes=3)
LOST = Finalization.OWNERSHIP_LOST


@pytest.fixture(autouse=True)
def observer(server, database):
    # Queue scans see the whole module database. Remove only this case's inserts.
    with server.connect(database) as conn:
        baseline = conn.execute(
            "SELECT coalesce(max(id), 0) FROM clinical_alerts"
        ).fetchone()[0]
        yield conn
        conn.execute("DELETE FROM clinical_alerts WHERE id > %s", (baseline,))


def store_for(factory):
    return EnrichmentStore(factory, max_attempts=3, lease_duration=LEASE)


@pytest.fixture
def exercise(server, database):
    async def execute(scenario, session_class):
        engine = server.engine(database)
        factory = async_sessionmaker(engine, class_=session_class)
        try:
            async with asyncio.timeout(10):
                await scenario(store_for(factory), factory)
        finally:
            await engine.dispose()

    return lambda scenario, cls=AsyncSession: asyncio.run(execute(scenario, cls))


def seed(conn, state="PENDING", attempts=0, *, future=False):
    # Dates relative to PostgreSQL, independent of the test runner's clock.
    offset = timedelta(hours=1 if future else -1)
    return conn.execute(
        """
        INSERT INTO clinical_alerts
          (event_id,event_timestamp,patient_id,heart_rate,status,timestamp,
           enrichment_status,enrichment_attempts,next_retry_at,lease_token,lease_expires_at)
        VALUES (%s,clock_timestamp(),'patient-a',130,'CRITICAL',clock_timestamp(),
                %s,%s,clock_timestamp()+%s::interval,%s,clock_timestamp()+%s::interval)
        RETURNING id
        """,
        (
            uuid4(),
            state,
            attempts,
            offset if state == "RETRY_PENDING" else None,
            uuid4() if state == "PROCESSING" else None,
            offset if state == "PROCESSING" else None,
        ),
    ).fetchone()[0]


def expire(conn, job):
    result = conn.execute(
        """
        UPDATE clinical_alerts SET lease_expires_at=clock_timestamp()-interval '1 second'
        WHERE id=%s AND lease_token=%s
        """,
        (job.alert_id, job.lease_token),
    )
    assert result.rowcount == 1


def immutable(row):
    return {
        key: row[key]
        for key in (
            "id",
            "event_id",
            "event_timestamp",
            "patient_id",
            "heart_rate",
            "status",
            "timestamp",
        )
    }


def test_rotation_and_exclusions(observer, exercise, rows):
    for state, attempts, future in [
        ("LEGACY", 0, False),
        ("FAILED", 1, False),
        ("RETRY_PENDING", 1, True),
        ("PROCESSING", 1, True),
    ]:
        seed(observer, state, attempts, future=future)
    first = seed(observer)
    second = seed(observer)
    retry = seed(observer, "RETRY_PENDING", 1)
    expired = seed(observer, "PROCESSING", 2)
    before = rows(8)

    async def scenario(store, factory):
        jobs = [await store.claim() for _ in range(4)]
        assert [j.alert_id for j in jobs] == [first, retry, expired, second]
        assert [j.attempts for j in jobs] == [1, 2, 3, 1]
        assert len({j.lease_token for j in jobs}) == 4
        assert all(j.lease_token.version == 4 for j in jobs)
        assert jobs[2].lease_token != before[-1]["lease_token"]
        assert await store.claim() is None
        assert await store.terminalize_exhausted(limit=5) == 0

    exercise(scenario)
    after = rows(8)
    assert after[:4] == before[:4]
    assert list(map(immutable, before)) == list(map(immutable, after))
    for row in after[4:]:
        assert row["enrichment_status"] == "PROCESSING"
        assert row["next_retry_at"] is None


def test_exhausted_backlog_does_not_block_claims(observer, exercise, rows):
    for state in ("PENDING", "PENDING", "PENDING", "RETRY_PENDING", "PROCESSING"):
        seed(observer, state, 3)
    seed(observer, "PROCESSING", 3, future=True)
    seed(observer, "RETRY_PENDING", 3, future=True)
    eligible = seed(observer)
    before = rows(8)

    async def scenario(store, factory):
        assert (await store.claim()).alert_id == eligible
        assert await store.claim() is None
        assert await store.terminalize_exhausted(limit=2) == 2
        assert [r["enrichment_status"] for r in rows(8)[:3]] == [
            "FAILED",
            "FAILED",
            "PENDING",
        ]
        assert await store.terminalize_exhausted(limit=2) == 2
        assert rows(8)[2]["enrichment_status"] == "PENDING"
        assert await store.terminalize_exhausted(limit=2) == 1
        assert await store.terminalize_exhausted(limit=2) == 0

    exercise(scenario)
    after = rows(8)
    assert after[5:7] == before[5:7]
    assert list(map(immutable, before)) == list(map(immutable, after))
    for row in after[:5]:
        assert row["enrichment_status"] == "FAILED"
        assert row["last_error_code"] == "ATTEMPTS_EXHAUSTED"
        assert row["enrichment_attempts"] == 3
        assert row["lease_token"] is row["lease_expires_at"] is None
        assert row["next_retry_at"] is None


def test_retry_and_last_attempt(observer, exercise, rows):
    seed(observer, "PENDING", 1)
    original = rows(1)[0]

    async def scenario(store, factory):
        job = await store.claim()
        result = await store.retry(job, ErrorCode.TIMEOUT, LEASE)
        assert result is Finalization.RETRY_PENDING
        retry = rows(1)[0]
        assert retry["enrichment_attempts"] == 2
        assert retry["last_error_code"] == "TIMEOUT"
        assert retry["lease_token"] is retry["lease_expires_at"] is None
        assert await store.claim() is None
        assert await store.complete(job, "late") is LOST
        observer.execute(
            "UPDATE clinical_alerts SET next_retry_at=clock_timestamp() WHERE id=%s",
            (job.alert_id,),
        )
        last = await store.claim()
        assert last.attempts == 3
        assert last.lease_token != job.lease_token
        assert rows(1)[0]["last_error_code"] is None
        # The persisted counter decides, even with an incorrect caller snapshot.
        result = await store.retry(replace(last, attempts=1), ErrorCode.TIMEOUT, LEASE)
        assert result is Finalization.FAILED
        assert await store.claim() is None

    exercise(scenario)
    failed = rows(1)[0]
    assert immutable(failed) == immutable(original)
    assert failed["enrichment_status"] == "FAILED"
    assert failed["enrichment_attempts"] == 3
    assert failed["next_retry_at"] is failed["lease_token"] is None
    assert failed["last_error_code"] == "TIMEOUT"


def test_reclaim_and_fencing(observer, exercise, rows):
    seed(observer)
    original = rows(1)[0]

    async def reject(store, job):
        snapshot = rows(1)
        assert await store.complete(job, "stale") is LOST
        assert await store.fail(job, ErrorCode.PATIENT_MISSING) is LOST
        assert await store.retry(job, ErrorCode.TIMEOUT, LEASE) is LOST
        assert rows(1) == snapshot

    async def scenario(store, factory):
        first = await store.claim()
        expire(observer, first)
        await reject(store, first)
        second = await store.claim()
        assert second.attempts == 2
        assert second.lease_token != first.lease_token
        await reject(store, first)
        result = await store.fail(second, ErrorCode.PATIENT_MISSING)
        assert result is Finalization.FAILED
        await reject(store, second)

    exercise(scenario)
    failed = rows(1)[0]
    assert immutable(failed) == immutable(original)
    assert failed["last_error_code"] == "PATIENT_MISSING"
    assert failed["enrichment_attempts"] == 2


def test_completion_and_ingestion_replay(reading, run, rows, exercise):
    assert run(reading) == ["INSERTED"]
    original = rows(1)[0]
    jobs = []

    async def claim(store, factory):
        jobs.append(await store.claim())

    exercise(claim)
    job = jobs[0]
    processing = rows(1)
    assert run(reading) == ["DUPLICATE"]
    assert rows(1) == processing

    async def complete(store, factory):
        assert await store.complete(job, "synthetic") is Finalization.COMPLETED
        assert await store.complete(job, "replacement") is LOST
        assert await store.claim() is None

    exercise(complete)
    completed = rows(1)[0]
    assert immutable(completed) == immutable(original)
    assert completed["ai_advice"] == "synthetic"
    assert completed["enriched_at"] is not None
    assert completed["lease_token"] is completed["lease_expires_at"] is None
    assert completed["next_retry_at"] is completed["last_error_code"] is None
    assert run(reading, dict(reading, heart_rate=111)) == ["DUPLICATE", "CONFLICT"]
    assert rows(1) == [completed]


def test_concurrent_claims(observer, exercise, rows):
    seed(observer)
    gate = asyncio.Barrier(2)
    pids = set()

    class Contender(AsyncSession):
        async def connection(self, **kwargs):
            conn = await super().connection(**kwargs)
            assert await conn.get_isolation_level() == "READ COMMITTED"
            pids.add(await conn.scalar(text("SELECT pg_backend_pid()")))
            await gate.wait()
            return conn

    async def scenario(store, factory):
        results = await asyncio.gather(store.claim(), store.claim())
        assert len(pids) == 2
        assert results.count(None) == 1
        assert sum(isinstance(r, ClaimedJob) for r in results) == 1

    exercise(scenario, Contender)
    assert rows(1)[0]["enrichment_attempts"] == 1


def test_skip_locked_first_row(observer, exercise):
    first = seed(observer)
    second = seed(observer)

    async def scenario(store, factory):
        with observer.transaction():
            observer.execute(
                "SELECT id FROM clinical_alerts WHERE id=%s FOR UPDATE", (first,)
            )
            assert (await store.claim()).alert_id == second
            assert await store.claim() is None
        assert (await store.claim()).alert_id == first

    exercise(scenario)


def test_competing_recovery_and_completion(observer, exercise, rows):
    seed(observer)

    async def scenario(store, factory):
        job = await store.claim()
        expire(observer, job)
        gate = asyncio.Barrier(2)

        async def recover():
            await gate.wait()
            return await store.claim()

        async def finalize():
            await gate.wait()
            return await store.complete(job, "expired")

        recovered, result = await asyncio.gather(recover(), finalize())
        assert result is LOST
        # SKIP LOCKED can skip the expired owner's short lock.
        if recovered is None:
            recovered = await store.claim()
        assert recovered.attempts == 2
        assert await store.complete(recovered, "current") is Finalization.COMPLETED

    exercise(scenario)
    assert rows(1)[0]["ai_advice"] == "current"


def test_lock_only_wait_crosses_expiry(observer, exercise, rows):
    seed(observer)

    async def scenario(store, factory):
        job = await store.claim()
        # Shorten the lease before taking a lock. The blocker must not UPDATE
        # the tuple during the wait: that would force PostgreSQL to recheck it.
        observer.execute(
            """UPDATE clinical_alerts SET lease_expires_at=clock_timestamp()
               + interval '1 second' WHERE id=%s""",
            (job.alert_id,),
        )
        with observer.transaction():
            observer.execute(
                "SELECT id FROM clinical_alerts WHERE id=%s FOR UPDATE", (job.alert_id,)
            )
            task = asyncio.create_task(store.complete(job, "too late"))
            while True:
                blocked, valid = observer.execute(
                    """
                    SELECT EXISTS (
                        SELECT FROM pg_stat_activity
                        WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid))
                    ), lease_expires_at > clock_timestamp()
                    FROM clinical_alerts WHERE id=%s
                    """,
                    (job.alert_id,),
                ).fetchone()
                assert valid and not task.done()
                if blocked:
                    break
                await asyncio.sleep(0.01)
            while observer.execute(
                "SELECT lease_expires_at > clock_timestamp() FROM clinical_alerts WHERE id=%s",
                (job.alert_id,),
            ).fetchone()[0]:
                await asyncio.sleep(0.01)
        assert await task is LOST
        assert rows(1)[0]["ai_advice"] is None
        assert (await store.claim()).attempts == 2

    exercise(scenario)


@pytest.mark.parametrize("operation", ["claim", "complete"])
@pytest.mark.parametrize("fault", ["rollback", "cancel", "lost_response"])
def test_transaction_faults(observer, exercise, rows, operation, fault):
    seed(observer)

    async def scenario(store, factory):
        job = await store.claim() if operation == "complete" else None
        before = rows(1)
        written = asyncio.Event()

        class InterruptedFactory:
            @asynccontextmanager
            async def begin(self):
                async with factory.begin() as session:
                    yield session
                    written.set()
                    if fault == "rollback":
                        raise SQLAlchemyError("simulated rollback")
                    if fault == "cancel":
                        await asyncio.Event().wait()
                # Real commit, simulated lost acknowledgement.
                raise ConnectionError("simulated lost response")

        interrupted = store_for(InterruptedFactory())
        call = interrupted.complete(job, "committed") if job else interrupted.claim()
        task = asyncio.create_task(call)
        await written.wait()
        if fault == "cancel":
            assert rows(1) == before
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert await task is StoreFailure.DB_FAILURE

        if fault != "lost_response":
            assert rows(1) == before
            if job:
                assert await store.complete(job, "retry") is Finalization.COMPLETED
            else:
                assert (await store.claim()).attempts == 1
        elif job:
            assert rows(1)[0]["ai_advice"] == "committed"
            assert await store.fail(job, ErrorCode.TIMEOUT) is LOST
        else:
            assert rows(1)[0]["enrichment_status"] == "PROCESSING"
            assert rows(1)[0]["enrichment_attempts"] == 1
            assert await store.claim() is None

    exercise(scenario)
