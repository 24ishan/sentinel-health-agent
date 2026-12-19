"""Staging only, using the reservation suite's disposable ORM database fixture."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest

import test_registry_reservations_postgres as reservations
from app.vector_db.document_preparation import PreparedChunk
from app.vector_db.registry_reservations import RegistryReservations
from app.vector_db.registry_staging import (
    ChunkConflict,
    RegistryStaging,
    StagingRejected,
    StagingTarget,
)

server = reservations.server
pytestmark = reservations.pytestmark
database = reservations.database
sessions = reservations.sessions
observer = reservations.observer
CONFIG = reservations.CONFIG
CHUNKS = tuple(PreparedChunk(i, i + 1, 2, 6, f"t{i:03}") for i in range(3))
PDF = replace(reservations.PDF, chunks=CHUNKS, page_count=4)
VECTOR = [0.1] * 768
BATCH = [(chunk, VECTOR) for chunk in CHUNKS]


@pytest.fixture
def target(sessions):
    run, factory = sessions
    doc = uuid4()
    result = run(RegistryReservations(factory).reserve(doc, PDF, CONFIG))
    return StagingTarget(doc, result.revision_id, result.lease, PDF, CONFIG)


def contents(observer, target):
    return observer.execute(
        """
        SELECT ordinal, page_number, start_offset, end_offset, content, embedding::text
        FROM knowledge_chunks WHERE index_id=%s ORDER BY ordinal
    """,
        (target.lease.index_id,),
    ).fetchall()


def state(observer, target):
    return observer.execute(
        """
        SELECT status, attempts, active_index_id, publication_generation
        FROM knowledge_indexes i JOIN knowledge_documents d ON i.document_id=d.id
        WHERE i.id=%s
    """,
        (target.lease.index_id,),
    ).fetchone()


def reject_all(sessions, target):
    run, factory = sessions
    stage = RegistryStaging(factory)
    for method in (stage.begin, stage.renew, stage.verify_complete):
        with pytest.raises(StagingRejected):
            run(method(target))
    with pytest.raises(StagingRejected):
        run(stage.store_batch(target, BATCH[:1]))


def test_begin_retry_reset_scoped_and_idempotent(sessions, target, observer):
    run, factory = sessions
    store = RegistryReservations(factory)
    stage = RegistryStaging(factory)
    other_config = replace(CONFIG, model_sha256="f" * 64)
    other_grant = run(store.reserve(target.document_id, PDF, other_config))
    other = replace(target, lease=other_grant.lease, config=other_config)
    for item in (target, other):
        run(stage.begin(item))
        assert run(stage.store_batch(item, BATCH)) == 3
    before = contents(observer, target)
    assert run(store.mark_failed(target.lease))
    grant = run(store.reserve(target.document_id, PDF, CONFIG, retry=True))
    retry = replace(target, lease=grant.lease)
    assert contents(observer, retry) == before
    reject_all(sessions, target)
    assert contents(observer, retry) == before
    run(stage.begin(retry))
    assert not contents(observer, retry) and contents(observer, other) == before
    assert state(observer, retry) == ("STAGING", 2, None, 0)
    assert run(stage.store_batch(retry, BATCH[:1])) == 1
    run(stage.begin(retry))
    assert contents(observer, retry) == before[:1]


def test_float32_replay_and_atomic_conflict(sessions, target, observer):
    run, factory = sessions
    stage = RegistryStaging(factory)
    with pytest.raises(StagingRejected):
        run(stage.store_batch(target, BATCH))
    with pytest.raises(StagingRejected):
        run(stage.verify_complete(target))
    run(stage.begin(target))
    assert not run(stage.verify_complete(target))
    assert run(stage.store_batch(target, BATCH[2:])) == 1
    before = contents(observer, target)
    # 0.1 and this exact binary32 value round to the same coordinates.
    assert (
        run(stage.store_batch(target, [(CHUNKS[2], [0.10000000149011612] * 768)])) == 0
    )
    with pytest.raises(ChunkConflict):
        run(stage.store_batch(target, BATCH[:2] + [(CHUNKS[2], [0.10000001] * 768)]))
    assert contents(observer, target) == before
    with pytest.raises(ValueError):
        run(stage.store_batch(target, [BATCH[0], (CHUNKS[1], [float("nan")] * 768)]))
    assert contents(observer, target) == before
    assert run(stage.store_batch(target, reversed(BATCH))) == 2
    assert run(stage.store_batch(target, BATCH)) == 0
    assert run(stage.verify_complete(target))
    assert state(observer, target) == ("STAGING", 1, None, 0)


def test_maximum_batch(sessions):
    run, factory = sessions
    doc = uuid4()
    chunks = tuple(PreparedChunk(i, 1, i, i + 1, "x") for i in range(32))
    prepared = replace(PDF, chunks=chunks)
    grant = run(RegistryReservations(factory).reserve(doc, prepared, CONFIG))
    target = StagingTarget(doc, grant.revision_id, grant.lease, prepared, CONFIG)
    stage = RegistryStaging(factory)
    run(stage.begin(target))
    assert run(stage.store_batch(target, ((chunk, VECTOR) for chunk in chunks))) == 32
    assert run(stage.verify_complete(target))


@pytest.mark.parametrize(
    "change",
    [
        "page_number=4",
        "start_offset=3,end_offset=7",
        "content='diff'",
        "embedding=array_fill(0::real, ARRAY[768])::vector",
    ],
)
def test_wrong_provenance_content_or_zero_vector(sessions, target, observer, change):
    run, factory = sessions
    stage = RegistryStaging(factory)
    run(stage.begin(target))
    assert run(stage.store_batch(target, BATCH)) == 3
    observer.execute(
        f"UPDATE knowledge_chunks SET {change} WHERE index_id=%s AND ordinal=1",
        (target.lease.index_id,),
    )
    before = contents(observer, target)
    assert not run(stage.verify_complete(target))
    with pytest.raises(ChunkConflict):
        run(stage.store_batch(target, BATCH))
    assert contents(observer, target) == before


def test_ordinal_gaps_and_extra_rows(sessions, target, observer):
    run, factory = sessions
    stage = RegistryStaging(factory)
    run(stage.begin(target))
    run(stage.store_batch(target, BATCH))
    observer.execute(
        "UPDATE knowledge_chunks SET ordinal=3 WHERE index_id=%s AND ordinal=1",
        (target.lease.index_id,),
    )
    assert not run(stage.verify_complete(target))
    run(stage.store_batch(target, BATCH))
    assert len(contents(observer, target)) == 4
    assert not run(stage.verify_complete(target))


def test_registry_mismatch_and_attempt_fences(sessions, target, observer):
    lease = target.lease
    for changed in (
        replace(target, document_id=uuid4()),
        replace(target, revision_id=uuid4()),
        replace(target, prepared=replace(PDF, content_sha256="e" * 64)),
        replace(target, prepared=replace(PDF, page_count=5)),
        replace(target, prepared=replace(PDF, chunks=CHUNKS[:2])),
        replace(target, config=replace(CONFIG, model_name="different")),
        replace(target, lease=replace(lease, token=uuid4())),
        replace(target, lease=replace(lease, attempt=2)),
        replace(target, lease=replace(lease, captured_generation=1)),
    ):
        reject_all(sessions, changed)
    assert state(observer, target) == ("RESERVED", 1, None, 0)
    assert not contents(observer, target)


@pytest.mark.parametrize("reason", ["expired", "stale", "active", "ready"])
def test_never_reset_protected_rows(sessions, target, observer, reason):
    run, factory = sessions
    stage = RegistryStaging(factory)
    run(stage.begin(target))
    run(stage.store_batch(target, BATCH))
    key = target.lease.index_id
    # Construct protected snapshots directly, including an inconsistent active reservation.
    observer.execute(
        "UPDATE knowledge_indexes SET status='RESERVED' WHERE id=%s", (key,)
    )
    if reason == "expired":
        observer.execute(
            "UPDATE knowledge_indexes SET lease_expires_at=clock_timestamp() WHERE id=%s",
            (key,),
        )
    elif reason == "stale":
        observer.execute(
            "UPDATE knowledge_documents SET publication_generation=1 WHERE id=%s",
            (target.document_id,),
        )
    elif reason == "active":
        observer.execute(
            "UPDATE knowledge_documents SET active_index_id=%s, publication_generation=1 WHERE id=%s",
            (key, target.document_id),
        )
        observer.execute(
            "UPDATE knowledge_indexes SET captured_generation=1 WHERE id=%s", (key,)
        )
        target = replace(target, lease=replace(target.lease, captured_generation=1))
    else:
        observer.execute(
            "UPDATE knowledge_indexes SET status='READY',ownership_token=NULL,lease_expires_at=NULL WHERE id=%s",
            (key,),
        )
    before = contents(observer, target), state(observer, target)
    reject_all(sessions, target)
    assert (contents(observer, target), state(observer, target)) == before


def test_renewal_preserves_attempt_and_status(sessions, target, observer):
    run, factory = sessions
    stage = RegistryStaging(factory, lease_seconds=600)
    for status in ("RESERVED", "STAGING"):
        new = run(stage.renew(target))
        assert new.expires_at > target.lease.expires_at
        assert new == replace(target.lease, expires_at=new.expires_at)
        assert state(observer, target) == (status, 1, None, 0)
        target = replace(target, lease=new)
        run(stage.begin(target))


@pytest.mark.parametrize("operation", ["renew", "reset"])
def test_expiry_during_lock_wait(sessions, target, observer, operation):
    run, factory = sessions
    stage = RegistryStaging(factory)
    run(stage.begin(target))
    run(stage.store_batch(target, BATCH))
    before = contents(observer, target)
    store = RegistryReservations(factory, lease_seconds=2)
    assert run(store.mark_failed(target.lease))
    grant = run(store.reserve(target.document_id, PDF, CONFIG, retry=True))
    target = replace(target, lease=grant.lease)
    waiter = reservations.ObservedTransactions(factory)
    blocked = RegistryStaging(waiter)
    lock = (
        "SELECT pg_backend_pid() FROM knowledge_indexes WHERE id=%s FOR UPDATE"
        if operation == "renew"
        else "SELECT pg_backend_pid() FROM knowledge_chunks WHERE index_id=%s FOR UPDATE"
    )

    async def exercise():
        async with asyncio.timeout(8):
            with observer.transaction():
                blocker = observer.execute(lock, (target.lease.index_id,)).fetchone()[0]
                call = blocked.renew if operation == "renew" else blocked.begin
                task = asyncio.create_task(call(target))
                await reservations.wait_for_lock(observer, waiter, blocker)

                def live():
                    return observer.execute(
                        "SELECT clock_timestamp() < %s", (target.lease.expires_at,)
                    ).fetchone()[0]

                assert live()
                while live():
                    await asyncio.sleep(0.05)
            with pytest.raises(StagingRejected):
                await task

    run(exercise())
    assert contents(observer, target) == before
    assert state(observer, target) == ("RESERVED", 2, None, 0)
    assert observer.execute(
        "SELECT lease_expires_at FROM knowledge_indexes WHERE id=%s",
        (target.lease.index_id,),
    ).fetchone() == (target.lease.expires_at,)
