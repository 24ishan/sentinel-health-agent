"""D4. Real PG17 ingestion, leases, patient reads and workers with fake AI."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import psycopg
import pytest
from langchain_core.documents import Document
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker

import test_alert_ingestion_postgres as ingestion
import test_enrichment_store_postgres as persistence
from test_rejection_postgres import MIGRATION_002

with patch("dotenv.load_dotenv"):
    from app.backend.enrichment_worker import run_worker
    from app.backend.services.alert_enrichment import AlertEnrichment
    from app.backend.services.enrichment_store import (
        ClaimedJob,
        EnrichmentStore,
        Finalization,
        StoreFailure,
    )
    from app.backend.services.enrichment_worker import EnrichmentWorker, WorkerSettings

server = ingestion.server
models = ingestion.models
database = ingestion.database
reading = ingestion.reading
rows = ingestion.rows
run = ingestion.run
observer = persistence.observer
pytestmark = ingestion.pytestmark

SETTINGS = WorkerSettings(concurrency=1, max_attempts=2, idle_interval=0.02)
ADVICE = "synthetic advice"


@pytest.fixture(scope="module")
def schema(server, database, models):
    # The migrated ingestion fixture supplies patients but no optional history.
    with server.connect(database) as conn:
        legacy = conn.execute(
            "SELECT * FROM clinical_alerts WHERE enrichment_status='LEGACY' ORDER BY id"
        ).fetchall()
        if legacy:
            assert len(legacy) == 4
            conn.execute(MIGRATION_002)

        async def prepare_history():
            engine = server.engine(database)
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(
                        models.MedicalHistory.__table__.create, checkfirst=True
                    )
            finally:
                await engine.dispose()

        asyncio.run(prepare_history())
        conn.execute(
            "INSERT INTO medical_history(patient_id, notes) VALUES ('patient-a', 'fixture notes')"
        )
        yield "migrated" if legacy else "fresh"
        remaining = conn.execute("SELECT * FROM clinical_alerts ORDER BY id").fetchall()
        assert remaining == legacy


@pytest.fixture
def exercise(schema, observer, server, database):
    async def execute(scenario):
        engine = server.engine(database)
        try:
            async with asyncio.timeout(12):
                await scenario(async_sessionmaker(engine, expire_on_commit=False))
            assert engine.pool.checkedout() == 0
        finally:
            await engine.dispose()

    return lambda scenario: asyncio.run(execute(scenario))


@pytest.fixture
def ai():
    return SimpleNamespace(
        initialize=AsyncMock(),
        retrieve_guidelines=AsyncMock(
            return_value=[Document(page_content="fixture guidance")]
        ),
        generate_once=AsyncMock(return_value=ADVICE),
        close=AsyncMock(),
    )


class ObservedStore(EnrichmentStore):
    """Observe outcomes only after the actual store returns."""

    def __init__(self, sessions):
        super().__init__(
            sessions,
            max_attempts=SETTINGS.max_attempts,
            lease_duration=timedelta(seconds=SETTINGS.lease_seconds),
        )
        self.jobs = []
        self.results = []
        self.failures = []

    async def fail(self, job, code):
        self.failures.append(code)
        return await super().fail(job, code)

    async def retry(self, job, code, delay):
        self.failures.append(code)
        return await super().retry(job, code, delay)

    async def claim(self):
        job = await super().claim()
        if isinstance(job, ClaimedJob):
            self.jobs.append(job)
        return job

    async def complete(self, job, advice):
        result = await super().complete(job, advice)
        self.results.append(result)
        return result


async def until(condition):
    while not condition():
        await asyncio.sleep(0.01)


async def drain(sessions, ai, *, store=None):
    """Run one real slot to its first idle poll or database cooldown."""
    stop = asyncio.Event()

    async def wait(event, seconds):
        if seconds == SETTINGS.maintenance_interval:
            await event.wait()
        else:
            event.set()

    store = store or ObservedStore(sessions)
    worker = EnrichmentWorker(
        store, AlertEnrichment(sessions, ai), SETTINGS, wait=wait, uniform=max
    )
    await worker.run(stop, ai.initialize)
    return store


def test_durable_before_generation_and_replay(exercise, reading, run, rows, ai):
    assert run(reading) == ["INSERTED"]
    (pending,) = rows(1)
    ingestion.assert_pending(pending, reading)
    assert run(reading) == ["DUPLICATE"]
    assert rows(1) == [pending]

    async def generate(prompt):
        (claimed,) = rows(1)
        assert claimed["enrichment_status"] == "PROCESSING"
        assert claimed["lease_token"] and claimed["enrichment_attempts"] == 1
        assert "fixture guidance" in prompt and "fixture notes" in prompt
        assert "patient-a" in prompt and "Allergies: Unknown" in prompt
        return ADVICE

    async def scenario(sessions):
        ai.generate_once.side_effect = generate
        store = await drain(sessions, ai)
        assert store.results == [Finalization.COMPLETED]

    exercise(scenario)
    (done,) = rows(1)
    assert persistence.immutable(done) == persistence.immutable(pending)
    assert done["enrichment_status"] == "COMPLETED"
    assert done["ai_advice"] == ADVICE and done["enriched_at"] is not None
    assert run(reading) == ["DUPLICATE"]
    assert rows(1) == [done]


@pytest.mark.parametrize("recover", [True, False])
def test_retry_due_and_exhaustion(exercise, reading, run, rows, ai, observer, recover):
    assert run(reading) == ["INSERTED"]
    error = ConnectionError("private transport detail")
    ai.generate_once.side_effect = [error, ADVICE if recover else error]

    async def scenario(sessions):
        before = observer.execute("SELECT clock_timestamp()").fetchone()[0]
        first = await drain(sessions, ai)
        (retry,) = rows(1)
        after = observer.execute("SELECT clock_timestamp()").fetchone()[0]
        assert retry["enrichment_status"] == "RETRY_PENDING"
        assert retry["last_error_code"] == "INFERENCE_FAILED"
        scheduled = retry["next_retry_at"] - timedelta(seconds=SETTINGS.retry_base)
        assert before <= scheduled <= after
        assert retry["enrichment_attempts"] == 1 and retry["lease_token"] is None
        assert await first.claim() is None
        observer.execute(
            "UPDATE clinical_alerts SET next_retry_at=clock_timestamp() WHERE id=%s",
            (retry["id"],),
        )
        second = await drain(sessions, ai)
        assert second.jobs[0].attempts == 2
        assert await second.claim() is None

    exercise(scenario)
    (final,) = rows(1)
    assert final["enrichment_attempts"] == 2 and final["next_retry_at"] is None
    assert final["enrichment_status"] == ("COMPLETED" if recover else "FAILED")
    assert final["last_error_code"] == (None if recover else "INFERENCE_FAILED")
    assert final["ai_advice"] == (ADVICE if recover else None)


def test_patient_reference(schema, exercise, observer, reading, run, rows, ai):
    # The historical alert table lacks the fresh schema's patient FK. Use a
    # separate synthetic patient with no history and leave all constraints on.
    observer.execute("INSERT INTO patients(id,full_name) VALUES ('old-key','fixture')")
    assert run(dict(reading, patient_id="old-key")) == ["INSERTED"]
    change = "UPDATE patients SET id='new-key' WHERE id='old-key'"
    if schema == "fresh":
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            observer.execute(change)
    else:
        assert observer.execute(change).rowcount == 1

    async def scenario(sessions):
        store = await drain(sessions, ai)
        assert await store.claim() is None

    exercise(scenario)
    (row,) = rows(1)
    assert row["patient_id"] == "old-key" and row["enrichment_attempts"] == 1
    if schema == "migrated":
        assert row["enrichment_status"] == "FAILED"
        assert row["last_error_code"] == "PATIENT_MISSING"
        ai.retrieve_guidelines.assert_not_awaited()
        ai.generate_once.assert_not_awaited()
    else:
        assert row["enrichment_status"] == "COMPLETED"


def test_two_workers_with_backlog(exercise, reading, run, rows, ai):
    events = [dict(reading, event_id=str(uuid4())) for _ in range(3)]
    assert run(*events) == ["INSERTED"] * 3

    async def scenario(sessions):
        gate = asyncio.Barrier(3)
        release = asyncio.Event()
        stop = asyncio.Event()
        stores = [ObservedStore(sessions) for _ in range(2)]

        async def generate(prompt):
            if not release.is_set():
                await gate.wait()
                await release.wait()
            return ADVICE

        ai.generate_once.side_effect = generate
        async with asyncio.TaskGroup() as group:
            for store in stores:
                worker = EnrichmentWorker(
                    store, AlertEnrichment(sessions, ai), SETTINGS
                )
                group.create_task(worker.run(stop, ai.initialize))
            await gate.wait()
            assert [len(s.jobs) for s in stores] == [1, 1]
            assert stores[0].jobs[0].alert_id != stores[1].jobs[0].alert_id
            states = [r["enrichment_status"] for r in rows(3)]
            assert states.count("PROCESSING") == 2 and states.count("PENDING") == 1
            release.set()
            await until(lambda: sum(len(s.results) for s in stores) == 3)
            stop.set()
        assert [r for s in stores for r in s.results] == [Finalization.COMPLETED] * 3
        assert len({job.alert_id for s in stores for job in s.jobs}) == 3

    exercise(scenario)
    assert all(
        r["enrichment_attempts"] == 1 and r["ai_advice"] == ADVICE for r in rows(3)
    )


def test_maintenance_during_inference(exercise, observer, reading, run, rows, ai):
    assert run(reading) == ["INSERTED"]

    async def scenario(sessions):
        stop = asyncio.Event()
        blocked = asyncio.Event()
        release = asyncio.Event()
        tick = asyncio.Event()
        first_sweep = asyncio.Event()

        async def generate(prompt):
            blocked.set()
            await release.wait()
            return ADVICE

        async def wait(event, seconds):
            if seconds == SETTINGS.maintenance_interval and not tick.is_set():
                first_sweep.set()
                await tick.wait()
            else:
                await event.wait()

        ai.generate_once.side_effect = generate
        worker = EnrichmentWorker(
            ObservedStore(sessions), AlertEnrichment(sessions, ai), SETTINGS, wait=wait
        )
        async with asyncio.TaskGroup() as group:
            group.create_task(worker.run(stop, ai.initialize))
            await blocked.wait()
            await first_sweep.wait()
            active = rows(1)[0]
            persistence.seed(observer, "PROCESSING", 2, future=True)
            other = rows(2)[1]
            persistence.seed(observer, "PROCESSING", 2)
            tick.set()
            await until(lambda: rows(3)[2]["enrichment_status"] == "FAILED")
            current, untouched, expired = rows(3)
            assert current == active and untouched == other
            assert expired["last_error_code"] == "ATTEMPTS_EXHAUSTED"
            stop.set()
            release.set()

    exercise(scenario)
    assert rows(3)[0]["enrichment_status"] == "COMPLETED"


def test_cancel_dispose_and_recover(
    exercise, server, database, reading, run, rows, ai, observer
):
    assert run(reading) == ["INSERTED"]

    async def scenario(sessions):
        engine = server.engine(database)
        owned = async_sessionmaker(engine)
        entered = asyncio.Event()
        order = []

        async def generate(prompt):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                order.append("generation")

        async def close():
            assert engine.pool.checkedout() == 0
            order.append("rag")

        @event.listens_for(engine.sync_engine, "engine_disposed")
        def disposed(sync_engine):
            order.append("database")

        ai.generate_once.side_effect = generate
        ai.close.side_effect = close
        async with asyncio.TaskGroup() as group:
            task = group.create_task(
                run_worker(
                    asyncio.Event(),
                    SETTINGS,
                    database_factory=lambda: (owned, engine),
                    rag_factory=lambda: ai,
                )
            )
            await entered.wait()
            (claimed,) = rows(1)
            task.cancel()
        assert task.cancelled() and order == ["generation", "rag", "database"]
        assert rows(1) == [claimed] and claimed["enrichment_status"] == "PROCESSING"
        old = ClaimedJob(
            claimed["id"],
            claimed["event_id"],
            claimed["event_timestamp"],
            claimed["patient_id"],
            claimed["heart_rate"],
            claimed["status"],
            claimed["enrichment_attempts"],
            claimed["lease_token"],
            claimed["lease_expires_at"],
        )
        store = ObservedStore(sessions)
        assert await store.claim() is None
        persistence.expire(observer, old)

        async def recovered(prompt):
            assert await store.complete(old, "stale") is Finalization.OWNERSHIP_LOST
            return ADVICE

        ai.generate_once.side_effect = recovered
        await drain(sessions, ai, store=store)
        (new,) = store.jobs
        assert new.attempts == 2 and new.lease_token != old.lease_token
        assert store.results == [Finalization.OWNERSHIP_LOST, Finalization.COMPLETED]
        assert await store.complete(old, "stale") is Finalization.OWNERSHIP_LOST
        assert rows(1)[0]["ai_advice"] == ADVICE

    exercise(scenario)


@pytest.mark.parametrize("lose_update", [1, 2], ids=["claim", "completion"])
def test_committed_but_unacknowledged(
    exercise, reading, run, rows, ai, observer, lose_update
):
    assert run(reading) == ["INSERTED"]
    committed = []

    class InterruptedSessions:
        @asynccontextmanager
        async def begin(self):
            updates = []

            def track(statement):
                if statement.is_update:
                    updates.append(True)

            async with self.sessions.begin() as session:
                event.listen(session.sync_session, "do_orm_execute", track)
                yield session
            # The real transaction has exited. Ignore read-only maintenance polls.
            if updates:
                committed.append(rows(1)[0]["enrichment_status"])
                if len(committed) == lose_update:
                    raise ConnectionError("simulated lost acknowledgement")

    async def scenario(sessions):
        interrupted = InterruptedSessions()
        interrupted.sessions = sessions
        store = ObservedStore(interrupted)
        await drain(sessions, ai, store=store)
        assert store.failures == []
        (row,) = rows(1)
        if lose_update == 1:
            assert committed == ["PROCESSING"]
            assert not store.jobs
            ai.retrieve_guidelines.assert_not_awaited()
            ai.generate_once.assert_not_awaited()
            assert await ObservedStore(sessions).claim() is None
            observer.execute(
                "UPDATE clinical_alerts SET lease_expires_at=clock_timestamp() WHERE id=%s",
                (row["id"],),
            )
            restarted = await drain(sessions, ai)
            assert restarted.jobs[0].attempts == 2
            assert restarted.jobs[0].lease_token != row["lease_token"]
        else:
            assert committed == ["PROCESSING", "COMPLETED"]
            assert store.results == [StoreFailure.DB_FAILURE]
            restarted = await drain(sessions, ai)
            assert not restarted.jobs and rows(1) == [row]
        assert rows(1)[0]["ai_advice"] == ADVICE
        ai.generate_once.assert_awaited_once()

    exercise(scenario)


def test_disposable_vector_lifecycle(exercise, database, observer, reading, run, rows):
    """Use real vector retrieval, synthetic embeddings and a fake LLM."""
    import sys

    from langchain_postgres import PGEngine, PGVectorStore

    config = SimpleNamespace(
        DATABASE_URL="",
        VECTOR_TABLE_NAME="fixture_vectors",
        MEDICAL_EMBEDDING_MODEL="unused",
        LLM_MODEL="unused",
    )
    with pytest.MonkeyPatch.context() as isolated:
        isolated.setitem(sys.modules, "app.utils.config", config)
        from app.backend.services.rag_service import MedicalRAG

    assert run(reading) == ["INSERTED"]
    observer.execute("CREATE EXTENSION vector")

    def clients():
        return observer.execute(
            """SELECT count(*) FROM pg_stat_activity
               WHERE datname=%s AND application_name='fixture_vector_pool'""",
            (database,),
        ).fetchone()[0]

    async def scenario(sessions):
        engine = PGEngine.from_connection_string(
            sessions.kw["bind"].url,
            connect_args={
                "timeout": 5,
                "command_timeout": 5,
                "ssl": False,
                "server_settings": {"application_name": "fixture_vector_pool"},
            },
        )
        rag = MedicalRAG.__new__(MedicalRAG)
        rag.engine = engine
        rag.is_initialized = False
        rag.vector_store = None
        rag.embeddings = SimpleNamespace(
            aembed_query=AsyncMock(return_value=[1.0, 0.0])
        )
        rag.llm = SimpleNamespace(ainvoke=AsyncMock(return_value=ADVICE))
        try:
            # Missing table is a schema error. Explicitly retry the same object
            # only after provisioning this synthetic table in the fixture.
            with pytest.raises(RuntimeError) as caught:
                await rag.initialize()
            assert isinstance(caught.value.__cause__, ValueError)
            assert not rag.is_initialized and rag.vector_store is None
            observer.execute(
                """CREATE TABLE fixture_vectors(
                    langchain_id uuid PRIMARY KEY, content text, embedding vector(2)
                )"""
            )
            observer.execute(
                "INSERT INTO fixture_vectors VALUES (%s,'synthetic guidance','[1,0]')",
                (uuid4(),),
            )
            await drain(sessions, rag)
            assert isinstance(rag.vector_store, PGVectorStore)
            assert "synthetic guidance" in rag.llm.ainvoke.await_args.args[0]
            assert rows(1)[0]["ai_advice"] == ADVICE
            assert clients() == 1
        finally:
            await rag.close()
        await until(lambda: clients() == 0)

    exercise(scenario)
