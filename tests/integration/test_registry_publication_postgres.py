"""Atomic registry publication on the shared disposable PostgreSQL 17 fixture."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

import test_registry_staging_postgres as staging
from app.vector_db import registry_publication as publication
from app.vector_db.registry_publication import (
    PublicationRejected,
    PublicationResult,
    PublicationStatus,
    RegistryPublication,
)
from app.vector_db.registry_reservations import RegistryReservations
from app.vector_db.registry_staging import (
    RegistryStaging,
    StagingRejected,
    StagingTarget,
)

server = staging.server
database = staging.database
observer = staging.observer
sessions = staging.sessions
pytestmark = staging.pytestmark


@pytest.fixture
def prepare(sessions):
    run, factory = sessions
    store = RegistryReservations(factory)
    stage = RegistryStaging(factory)

    def create(doc=None, label="a", *, reserved=False):
        doc = doc or uuid4()
        chunks = tuple(
            replace(chunk, text=label + chunk.text[1:]) for chunk in staging.CHUNKS
        )
        pdf = replace(staging.PDF, content_sha256=label * 64, chunks=chunks)
        result = run(store.reserve(doc, pdf, staging.CONFIG))
        target = StagingTarget(
            doc, result.revision_id, result.lease, pdf, staging.CONFIG
        )
        if not reserved:
            run(stage.begin(target))
            assert run(
                stage.store_batch(target, ((chunk, staging.VECTOR) for chunk in chunks))
            ) == len(chunks)
            assert run(stage.verify_complete(target))
        return target

    return create


def snapshot(observer, target):
    # xmin also detects unnecessary writes on replay.
    return observer.execute(
        """
        SELECT d.active_index_id, d.publication_generation, d.xmin::text,
               i.status, i.ownership_token, i.lease_expires_at, i.xmin::text
          FROM knowledge_documents d JOIN knowledge_indexes i ON i.document_id=d.id
         WHERE d.id=%s AND i.id=%s
    """,
        (target.document_id, target.lease.index_id),
    ).fetchone()


def test_replacement_and_lost_ack(sessions, prepare, observer):
    run, factory = sessions
    publisher = RegistryPublication(factory)
    uncertain = RegistryPublication(
        staging.reservations.ObservedTransactions(factory, lose_ack=True)
    )
    first = prepare()
    original = staging.contents(observer, first)
    with pytest.raises(ConnectionError):
        run(uncertain.publish(first))
    committed = snapshot(observer, first)
    assert committed[:2] == (first.lease.index_id, 1)
    assert committed[3:6] == ("READY", None, None)
    assert run(publisher.publish(first)) == PublicationResult(
        PublicationStatus.ALREADY_ACTIVE, 1
    )
    assert snapshot(observer, first) == committed
    with pytest.raises(StagingRejected):
        run(RegistryStaging(factory).begin(first))

    second = prepare(first.document_id, "b")
    assert run(publisher.publish(second)) == PublicationResult(
        PublicationStatus.PUBLISHED, 2
    )
    replaced = snapshot(observer, first)
    assert replaced[:2] == (second.lease.index_id, 2)
    assert replaced[3:] == committed[3:]
    assert run(publisher.publish(first)) == PublicationResult(
        PublicationStatus.READY_INACTIVE, 2
    )
    assert snapshot(observer, first) == replaced
    assert staging.contents(observer, first) == original


def test_explicit_rollback_replay_and_aba(sessions, prepare, observer):
    run, factory = sessions
    publisher = RegistryPublication(factory)
    first = prepare()
    doc = first.document_id
    run(publisher.publish(first))
    second = prepare(doc, "b")
    stale = prepare(doc, "c")
    run(publisher.publish(second))
    before = [staging.contents(observer, t) for t in (first, second)]
    uncertain = RegistryPublication(
        staging.reservations.ObservedTransactions(factory, lose_ack=True)
    )
    with pytest.raises(ConnectionError):
        run(uncertain.activate(doc, first.lease.index_id, 2))
    restored = snapshot(observer, first)
    assert restored[:2] == (first.lease.index_id, 3)
    for expected in (2, 3):
        assert run(
            publisher.activate(doc, first.lease.index_id, expected)
        ) == PublicationResult(PublicationStatus.ALREADY_ACTIVE, 3)
    # Same pointer as generation 1, but neither old operation may now win.
    with pytest.raises(PublicationRejected):
        run(publisher.activate(doc, second.lease.index_id, 1))
    with pytest.raises(PublicationRejected):
        run(publisher.publish(stale))
    assert snapshot(observer, first) == restored
    assert run(publisher.activate(doc, second.lease.index_id, 3)) == PublicationResult(
        PublicationStatus.ACTIVATED, 4
    )
    assert [staging.contents(observer, t) for t in (first, second)] == before


@pytest.mark.parametrize(
    "mutation",
    [
        "DELETE FROM knowledge_chunks WHERE index_id=%s AND ordinal=1",
        "UPDATE knowledge_chunks SET ordinal=5 WHERE index_id=%s AND ordinal=1",
        "UPDATE knowledge_chunks SET page_number=4 WHERE index_id=%s AND ordinal=1",
        "UPDATE knowledge_chunks SET start_offset=3, end_offset=7 WHERE index_id=%s AND ordinal=1",
        "UPDATE knowledge_chunks SET content='diff' WHERE index_id=%s AND ordinal=1",
        "UPDATE knowledge_chunks SET embedding=array_fill(0::real,ARRAY[768])::vector WHERE index_id=%s AND ordinal=1",
    ],
)
def test_publish_rechecks_after_successful_verification(
    sessions, prepare, observer, mutation
):
    run, factory = sessions
    target = prepare()
    observer.execute(mutation, (target.lease.index_id,))
    before = snapshot(observer, target)
    with pytest.raises(PublicationRejected):
        run(RegistryPublication(factory).publish(target))
    assert snapshot(observer, target) == before


@pytest.mark.parametrize(
    "mutation",
    [
        "DELETE FROM knowledge_chunks WHERE index_id=%s AND ordinal=1",
        "UPDATE knowledge_chunks SET ordinal=5 WHERE index_id=%s AND ordinal=1",
        "UPDATE knowledge_chunks SET page_number=5 WHERE index_id=%s AND ordinal=1",
        "UPDATE knowledge_chunks SET embedding=array_fill(0::real,ARRAY[768])::vector WHERE index_id=%s AND ordinal=1",
    ],
)
def test_activation_rejects_invalid_retained_rows(
    sessions, prepare, observer, mutation
):
    run, factory = sessions
    publisher = RegistryPublication(factory)
    first = prepare()
    run(publisher.publish(first))
    second = prepare(first.document_id, "b")
    run(publisher.publish(second))
    observer.execute(mutation, (first.lease.index_id,))
    before = snapshot(observer, second)
    with pytest.raises(PublicationRejected):
        run(publisher.activate(first.document_id, first.lease.index_id, 2))
    assert snapshot(observer, second) == before


def test_identity_state_and_ownership(sessions, prepare, observer):
    run, factory = sessions
    publisher = RegistryPublication(factory)
    target = prepare()
    other = prepare(reserved=True)
    before = snapshot(observer, target)
    lease = target.lease
    for invalid in (
        other,
        replace(target, document_id=other.document_id),
        replace(target, revision_id=other.revision_id),
        replace(target, prepared=replace(target.prepared, content_sha256="f" * 64)),
        replace(target, config=replace(target.config, model_name="changed")),
        replace(target, lease=replace(lease, token=uuid4())),
        replace(target, lease=replace(lease, attempt=2)),
        replace(target, lease=replace(lease, captured_generation=1)),
    ):
        with pytest.raises(PublicationRejected):
            run(publisher.publish(invalid))
    with pytest.raises(PublicationRejected):
        run(publisher.activate(target.document_id, lease.index_id, 0))
    assert snapshot(observer, target) == before
    run(publisher.publish(target))
    with pytest.raises(PublicationRejected):
        run(publisher.activate(other.document_id, lease.index_id, 0))
    with pytest.raises(PublicationRejected):
        run(publisher.publish(replace(target, revision_id=other.revision_id)))


def test_expired_and_superseded_owner(sessions, prepare, observer):
    run, factory = sessions
    target = prepare()
    publisher = RegistryPublication(factory)
    observer.execute(
        "UPDATE knowledge_indexes SET lease_expires_at=clock_timestamp() WHERE id=%s",
        (target.lease.index_id,),
    )
    with pytest.raises(PublicationRejected):
        run(publisher.publish(target))
    grant = run(
        RegistryReservations(factory).reserve(
            target.document_id, target.prepared, target.config, retry=True
        )
    )
    retry = replace(target, lease=grant.lease)
    stage = RegistryStaging(factory)
    run(stage.begin(retry))
    run(stage.store_batch(retry, ((c, staging.VECTOR) for c in retry.prepared.chunks)))
    with pytest.raises(PublicationRejected):
        run(publisher.publish(target))
    assert run(publisher.publish(retry)).generation == 1


def test_database_failure_after_both_writes(sessions, prepare, observer, monkeypatch):
    run, factory = sessions
    publisher = RegistryPublication(factory)
    first = prepare()
    run(publisher.publish(first))
    second = prepare(first.document_id, "b")
    before = snapshot(observer, second)
    switch = publication._switch

    async def fail(session, *args):
        assert await switch(session, *args) == 2
        assert snapshot(observer, second) == before
        await session.execute(text("SELECT 1 / 0"))

    with monkeypatch.context() as patch:
        patch.setattr(publication, "_switch", fail)
        with pytest.raises(DBAPIError) as failure:
            run(publisher.publish(second))
        assert failure.value.orig.sqlstate == "22012"
    assert snapshot(observer, second) == before
    assert run(publisher.publish(second)).generation == 2


def test_competing_publications(sessions, prepare, observer):
    run, factory = sessions
    first = prepare()
    second = prepare(first.document_id, "b")
    before = snapshot(observer, first)
    leader = staging.reservations.ObservedTransactions(factory, pause=True)
    waiter = staging.reservations.ObservedTransactions(factory)

    async def lose():
        with pytest.raises(PublicationRejected):
            await RegistryPublication(waiter).publish(second)

    async def race():
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            winner = group.create_task(RegistryPublication(leader).publish(first))
            await leader.pending.wait()
            group.create_task(lose())
            await staging.reservations.wait_for_lock(observer, waiter, leader.pid)
            assert snapshot(observer, first) == before
            leader.release.set()
        return winner.result()

    assert run(race()).generation == 1
    assert staging.state(observer, second) == ("STAGING", 1, first.lease.index_id, 1)
    assert snapshot(observer, second)[4] == second.lease.token


def test_expiry_while_rechecking_chunks(sessions, prepare, observer):
    run, factory = sessions
    target = prepare()
    key = target.lease.index_id
    waiter = staging.reservations.ObservedTransactions(factory)
    observer.execute(
        "UPDATE knowledge_indexes SET lease_expires_at=clock_timestamp()+interval '2 seconds' WHERE id=%s",
        (key,),
    )
    before = snapshot(observer, target)

    async def exercise():
        async with asyncio.timeout(8):
            with observer.transaction():
                blocker = observer.execute(
                    "SELECT pg_backend_pid() FROM knowledge_chunks WHERE index_id=%s FOR UPDATE",
                    (key,),
                ).fetchone()[0]
                task = asyncio.create_task(RegistryPublication(waiter).publish(target))
                await staging.reservations.wait_for_lock(observer, waiter, blocker)

                def live():
                    return observer.execute(
                        "SELECT clock_timestamp() < %s", (before[5],)
                    ).fetchone()[0]

                assert live()
                while live():
                    await asyncio.sleep(0.05)
            with pytest.raises(PublicationRejected):
                await task

    run(exercise())
    assert snapshot(observer, target) == before
