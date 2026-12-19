"""Real transactional races in a fresh ORM database on the isolated PG17 fixture."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

import test_alert_migration as migration
from app.vector_db.document_preparation import (
    PreparationConfig,
    PreparedChunk,
    PreparedDocument,
)
from app.vector_db.registry_contracts import IndexConfiguration
from app.vector_db.registry_models import RegistryBase
from app.vector_db.registry_reservations import RegistryReservations, ReservationStatus

server = migration.server
pytestmark = migration.pytestmark
CONFIG = IndexConfiguration(
    preparation=PreparationConfig(),
    parser_name="synthetic",
    parser_version="1",
    embedding_provider="synthetic",
    model_name="fake",
    model_sha256="a" * 64,
)
PDF = PreparedDocument(
    "guide.pdf", "b" * 64, CONFIG.preparation, 2, (PreparedChunk(0, 1, 0, 4, "text"),)
)


@pytest.fixture(scope="module")
def database(server):
    db = server.new_database()
    with server.connect(db) as connection:
        connection.execute("CREATE EXTENSION vector")

    async def create():
        engine = server.engine(db)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(RegistryBase.metadata.create_all)
        finally:
            await engine.dispose()

    asyncio.run(create())
    return db


@pytest.fixture
def observer(server, database):
    with server.connect(database) as connection:
        yield connection


@pytest.fixture
def sessions(server, database):
    engine = server.engine(database)
    with asyncio.Runner() as runner:
        try:
            yield runner.run, async_sessionmaker(engine)
        finally:
            runner.run(engine.dispose())


class ObservedTransactions:
    """Expose backend identity and control acknowledgment around a real commit."""

    def __init__(self, factory, *, pause=False, lose_ack=False):
        self.factory = factory
        self.pid = None
        self.pending = asyncio.Event()
        self.release = asyncio.Event()
        self.pause = pause
        self.lose_ack = lose_ack

    @asynccontextmanager
    async def begin(self):
        async with self.factory.begin() as session:
            self.pid = await session.scalar(text("SELECT pg_backend_pid()"))
            yield session
            self.pending.set()
            if self.pause:
                await self.release.wait()
        if self.lose_ack:
            raise ConnectionError("simulated lost commit acknowledgment")


async def wait_for_lock(observer, waiter, blocker):
    async with asyncio.timeout(5):
        while (
            waiter.pid is None
            or blocker
            not in observer.execute(
                "SELECT pg_blocking_pids(%s)", (waiter.pid,)
            ).fetchone()[0]
        ):
            await asyncio.sleep(0.01)
    assert waiter.pid != blocker


@pytest.mark.parametrize("retry", [False, True])
def test_concurrent_duplicate(sessions, observer, retry):
    run, factory = sessions
    doc = uuid4()
    if retry:
        store = RegistryReservations(factory)
        initial = run(store.reserve(doc, PDF, CONFIG))
        assert run(store.mark_failed(initial.lease))

    async def race():
        leader = ObservedTransactions(factory, pause=True)
        follower = ObservedTransactions(factory)
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            one = group.create_task(
                RegistryReservations(leader).reserve(doc, PDF, CONFIG, retry=retry)
            )
            await leader.pending.wait()
            two = group.create_task(
                RegistryReservations(follower).reserve(
                    doc, replace(PDF, source_name="renamed.pdf"), CONFIG, retry=retry
                )
            )
            await wait_for_lock(observer, follower, leader.pid)
            assert not one.done() and not two.done()
            leader.release.set()
        return one.result(), two.result()

    first, duplicate = run(race())
    assert first.status == ReservationStatus.ACQUIRED
    assert duplicate.status == ReservationStatus.IN_PROGRESS and duplicate.lease is None
    assert (
        first.index_id == duplicate.index_id
        and first.revision_id == duplicate.revision_id
    )
    assert first.lease.attempt == (2 if retry else 1)
    assert first.lease.token.version == 4 and str(first.lease.token) not in repr(first)
    assert observer.execute(
        """
        SELECT r.source_name, i.attempts, i.ownership_token, i.lease_expires_at
        FROM knowledge_revisions r JOIN knowledge_indexes i ON r.id=i.revision_id
        WHERE r.document_id=%s
    """,
        (doc,),
    ).fetchall() == [
        (
            PDF.source_name,
            first.lease.attempt,
            first.lease.token,
            first.lease.expires_at,
        )
    ]


def test_identity_and_manifest(sessions, observer):
    run, factory = sessions
    store = RegistryReservations(factory)
    doc = uuid4()
    first = run(store.reserve(doc, PDF, CONFIG))
    provenance = "SELECT source_name, created_at FROM knowledge_revisions WHERE id=%s"
    before = observer.execute(provenance, (first.revision_id,)).fetchone()
    renamed = replace(PDF, source_name="updated.pdf")
    replay = run(store.reserve(doc, renamed, CONFIG))
    assert replay.status == ReservationStatus.IN_PROGRESS
    assert observer.execute(provenance, (replay.revision_id,)).fetchone() == before
    assert before[0] == PDF.source_name
    for config in [
        replace(CONFIG, model_sha256="d" * 64),
        replace(CONFIG, preparation=PreparationConfig(chunk_overlap=50)),
    ]:
        other = run(
            store.reserve(doc, replace(renamed, config=config.preparation), config)
        )
        assert other.status == ReservationStatus.ACQUIRED
        assert (
            other.revision_id == first.revision_id and other.index_id != first.index_id
        )
    same_bytes = run(store.reserve(uuid4(), PDF, CONFIG))
    new_bytes = run(store.reserve(doc, replace(PDF, content_sha256="c" * 64), CONFIG))
    assert len({first.revision_id, same_bytes.revision_id, new_bytes.revision_id}) == 3
    for inconsistent in [
        replace(PDF, page_count=3),
        replace(PDF, chunks=PDF.chunks + (PreparedChunk(1, 2, 0, 1, "z"),)),
    ]:
        conflict = run(store.reserve(doc, inconsistent, CONFIG, retry=True))
        assert conflict.status == ReservationStatus.CONFLICT and conflict.lease is None


def test_failure_fences_and_exhaustion(sessions, observer):
    run, factory = sessions
    store = RegistryReservations(factory)
    doc = uuid4()
    lease = run(store.reserve(doc, PDF, CONFIG)).lease
    remaining = observer.execute(
        "SELECT extract(epoch FROM lease_expires_at-clock_timestamp()) FROM knowledge_indexes WHERE id=%s",
        (lease.index_id,),
    ).fetchone()[0]
    assert 270 < remaining <= 300
    for attempt in range(1, 4):
        assert lease.attempt == attempt
        assert not run(store.mark_failed(replace(lease, token=uuid4())))
        assert not run(store.mark_failed(replace(lease, attempt=attempt + 1)))
        assert run(store.mark_failed(lease))
        assert not run(store.mark_failed(lease))
        if attempt < 3:
            assert (
                run(store.reserve(doc, PDF, CONFIG)).status
                == ReservationStatus.RETRY_REQUIRED
            )
            new = run(store.reserve(doc, PDF, CONFIG, retry=True)).lease
            assert new.token != lease.token and new.index_id == lease.index_id
            assert not run(store.mark_failed(lease))
            lease = new
    result = run(store.reserve(doc, PDF, CONFIG, retry=True))
    assert result.status == ReservationStatus.EXHAUSTED and result.lease is None


def test_expired_staging_preserves_chunks(sessions, observer):
    run, factory = sessions
    store = RegistryReservations(factory, max_attempts=2)
    doc = uuid4()
    first = run(store.reserve(doc, PDF, CONFIG)).lease
    observer.execute(
        """INSERT INTO knowledge_chunks
        (index_id, ordinal, page_number, start_offset, end_offset, content, embedding)
        VALUES (%s,0,1,0,4,'text',array_fill(1::real, ARRAY[768])::vector)""",
        (first.index_id,),
    )
    expire = "UPDATE knowledge_indexes SET status='STAGING', lease_expires_at=clock_timestamp() WHERE id=%s"
    observer.execute(expire, (first.index_id,))
    assert not run(store.mark_failed(first))
    assert (
        run(store.reserve(doc, PDF, CONFIG)).status == ReservationStatus.RETRY_REQUIRED
    )
    second = run(store.reserve(doc, PDF, CONFIG, retry=True)).lease
    assert second.attempt == 2 and second.token != first.token
    assert not run(store.mark_failed(first))
    assert (
        run(store.reserve(doc, PDF, CONFIG, retry=True)).status
        == ReservationStatus.IN_PROGRESS
    )
    observer.execute(expire, (first.index_id,))
    assert (
        run(store.reserve(doc, PDF, CONFIG, retry=True)).status
        == ReservationStatus.EXHAUSTED
    )
    assert observer.execute(
        "SELECT content FROM knowledge_chunks WHERE index_id=%s", (first.index_id,)
    ).fetchall() == [("text",)]


def test_ready_and_stale_generation(sessions, observer):
    run, factory = sessions
    store = RegistryReservations(factory)
    doc = uuid4()
    first = run(store.reserve(doc, PDF, CONFIG))
    observer.execute(
        """UPDATE knowledge_indexes SET status='READY', ownership_token=NULL,
                        lease_expires_at=NULL WHERE id=%s""",
        (first.index_id,),
    )
    assert (
        run(store.reserve(doc, PDF, CONFIG, retry=True)).status
        == ReservationStatus.COMPLETED_INACTIVE
    )
    assert observer.execute(
        "SELECT active_index_id,publication_generation FROM knowledge_documents WHERE id=%s",
        (doc,),
    ).fetchone() == (None, 0)
    observer.execute(
        "UPDATE knowledge_documents SET active_index_id=%s,publication_generation=1 WHERE id=%s",
        (first.index_id, doc),
    )
    assert (
        run(store.reserve(doc, PDF, CONFIG, retry=True)).status
        == ReservationStatus.ALREADY_ACTIVE
    )
    changed = replace(PDF, content_sha256="f" * 64)
    second = run(store.reserve(doc, changed, CONFIG))
    assert second.lease.captured_generation == 1
    assert run(store.mark_failed(second.lease))
    # Simulate replacement and rollback to the same pointer in fixture data.
    observer.execute(
        "UPDATE knowledge_documents SET active_index_id=NULL,publication_generation=2 WHERE id=%s",
        (doc,),
    )
    observer.execute(
        "UPDATE knowledge_documents SET active_index_id=%s,publication_generation=3 WHERE id=%s",
        (first.index_id, doc),
    )
    result = run(store.reserve(doc, changed, CONFIG, retry=True))
    assert result.status == ReservationStatus.CONFLICT and result.lease is None
    assert observer.execute(
        """SELECT active_index_id,publication_generation,captured_generation,attempts
        FROM knowledge_documents d JOIN knowledge_indexes i ON d.id=i.document_id WHERE i.id=%s""",
        (second.index_id,),
    ).fetchone() == (first.index_id, 3, 1, 1)


def test_ambiguous_commit(sessions, observer):
    run, factory = sessions
    doc = uuid4()
    uncertain = RegistryReservations(ObservedTransactions(factory, lose_ack=True))
    with pytest.raises(ConnectionError):
        run(uncertain.reserve(doc, PDF, CONFIG))
    service = RegistryReservations(factory)
    replay = run(service.reserve(doc, PDF, CONFIG))
    assert replay.status == ReservationStatus.IN_PROGRESS and replay.lease is None
    assert observer.execute(
        "SELECT attempts FROM knowledge_indexes WHERE document_id=%s", (doc,)
    ).fetchall() == [(1,)]


def test_failure_waiting_past_expiry(sessions, observer):
    run, factory = sessions
    waiter = ObservedTransactions(factory)
    grant = run(
        RegistryReservations(factory, lease_seconds=2).reserve(uuid4(), PDF, CONFIG)
    )

    async def exercise():
        async with asyncio.timeout(8), asyncio.TaskGroup() as group:
            with observer.transaction():
                pid = observer.execute(
                    "SELECT pg_backend_pid() FROM knowledge_indexes WHERE id=%s FOR UPDATE",
                    (grant.index_id,),
                ).fetchone()[0]
                task = group.create_task(
                    RegistryReservations(waiter).mark_failed(grant.lease)
                )
                await wait_for_lock(observer, waiter, pid)
                assert observer.execute(
                    "SELECT clock_timestamp() < %s", (grant.lease.expires_at,)
                ).fetchone()[0]
                while observer.execute(
                    "SELECT clock_timestamp() < %s", (grant.lease.expires_at,)
                ).fetchone()[0]:
                    await asyncio.sleep(0.05)
        assert not task.result()

    run(exercise())
