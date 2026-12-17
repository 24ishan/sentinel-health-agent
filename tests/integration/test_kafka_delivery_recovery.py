"""Opt-in recovery checks against only the disposable Kafka and PG17 fixtures."""

import asyncio
import threading
from contextlib import asynccontextmanager
from functools import partial
from uuid import uuid4

import pytest
from kafka import KafkaConsumer
from kafka.errors import (
    KafkaTimeoutError,
    NoOffsetForPartitionError,
    OffsetOutOfRangeError,
)
from psycopg import sql
from sqlalchemy import event

import kafka_test_support as support
import test_kafka_delivery_integration as delivery_tests

pytestmark = support.marks
server = delivery_tests.server
models = delivery_tests.models
reading = delivery_tests.reading
rows = delivery_tests.rows
rejections = delivery_tests.rejections
broker = support.broker
topic = support.topic
produce = support.produce
database = support.database
run = support.run
encode = delivery_tests.encode


@pytest.fixture(scope="module")
def service(models):
    from app.backend.services import kafka_delivery

    return kafka_delivery


def another(reading):
    return dict(reading, event_id=str(uuid4()))


def assert_alerts(rows, *expected):
    for row, reading in zip(rows(len(expected)), expected, strict=True):
        delivery_tests.ingestion.assert_pending(row, reading)


def coordinator(service, topic, sessions, **options):
    return service.KafkaDeliveryCoordinator(
        sessions, bootstrap_servers=topic.broker.endpoint, topic=topic.name, **options
    )


@asynccontextmanager
async def running(consumer):
    """For tests that explicitly control the end of a coordinator run."""
    task = asyncio.create_task(consumer.run())
    try:
        yield task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 8)
        elif not task.cancelled():
            task.result()


@pytest.mark.parametrize("table", ["clinical_alerts", "ingestion_rejections"])
def test_write_denied_then_restored(
    service, server, database, topic, produce, run, rows, rejections, reading, table
):
    rejecting = table == "ingestion_rejections"
    value = b"{" if rejecting else encode(reading)
    head = produce(value)
    following = another(reading)
    tail = produce(encode(following))
    role = sql.Identifier("writer_" + uuid4().hex)
    target = sql.Identifier(table)

    async def scenario(sessions):
        # SET LOCAL scopes the restricted role to each real ingestion transaction.
        engine = sessions.kw["bind"].sync_engine
        set_role = sql.SQL("SET LOCAL ROLE {}").format(role).as_string()
        denied = []

        @event.listens_for(engine, "begin")
        def restrict(conn):
            conn.exec_driver_sql(set_role)

        @event.listens_for(engine, "handle_error")
        def observe_error(context):
            denied.append(context.original_exception.sqlstate)

        attempts = asyncio.Queue()

        async def observe(record, factory):
            outcome = await service.handle_record(record, factory)
            attempts.put_nowait((record.offset, outcome))
            return outcome

        async with support.delivery(topic, sessions, handler=observe) as committed:
            for _ in range(2):
                assert await asyncio.wait_for(attempts.get(), 12) == (
                    head.offset,
                    service.RecordOutcome.RETRY_DB_FAILURE,
                )
            assert denied == ["42501", "42501"]
            assert topic.offsets() == {0: head.offset}
            assert rows(0) == rejections() == []
            admin.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(target, role))
            await committed({0: tail.offset + 1})
            if rejecting:
                delivery_tests.check_rejection(
                    rejections, head, "MALFORMED_JSON", value
                )
                assert_alerts(rows, following)
            else:
                assert_alerts(rows, reading, following)
                assert rejections() == []

    with server.connect(database) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
        for grant in (
            "GRANT SELECT, UPDATE ON patients TO {}",
            "GRANT SELECT, INSERT ON clinical_alerts, ingestion_rejections TO {}",
            "GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {}",
        ):
            admin.execute(sql.SQL(grant).format(role))
        admin.execute(sql.SQL("REVOKE INSERT ON {} FROM {}").format(target, role))
        run(scenario)


def test_restart_after_persistence(
    service, topic, produce, run, reading, rows, rejections
):
    head = produce(encode(reading))

    async def scenario(sessions):
        durable = asyncio.Event()

        async def hold_result(record, factory):
            result = await service.handle_record(record, factory)
            assert result.ack_eligible
            durable.set()
            await asyncio.wait_for(asyncio.Event().wait(), 20)

        first = coordinator(service, topic, sessions, handler=hold_result)
        async with running(first) as task:
            await asyncio.wait_for(durable.wait(), 10)
            original = rows(1)
            assert_alerts(rows, reading)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 8)
        assert topic.offsets() == {0: head.offset}
        replayed = []

        async def observe(record, factory):
            replayed.append(record.offset)
            return await service.handle_record(record, factory)

        async with support.delivery(topic, sessions, handler=observe) as committed:
            await committed({0: head.offset + 1})
        assert replayed == [head.offset]
        assert rows(1) == original
        assert rejections() == []

    run(scenario)


class TestStrictPosition:
    @pytest.fixture
    def topic(self, broker):
        # Override the usual initialized topic while reusing the same producer.
        return support.create_topic(broker, 1)

    @pytest.mark.parametrize(
        "expected",
        [NoOffsetForPartitionError, OffsetOutOfRangeError],
        ids=["missing", "out-of-range"],
    )
    def test_strict_position(
        self, service, topic, produce, run, rows, rejections, reading, expected
    ):
        (tp,) = topic.partitions
        if expected is OffsetOutOfRangeError:
            topic.initialize()
            initial = {0: 0}
        else:
            topic.require_missing_offsets()
            initial = {0: -1}
        for offset in range(2):
            assert produce(encode(another(reading))).offset == offset
        if expected is OffsetOutOfRangeError:
            topic.broker.verify()
            if not topic.name.startswith("sentinel-test-") or tp.topic != topic.name:
                raise RuntimeError("Unsafe delete_records target")
            topic.broker.admin.delete_records({tp: 1}, timeout_ms=10000)
            with topic.assigned_consumer() as reader:
                assert reader.beginning_offsets([tp]) == {tp: 1}
                assert reader.end_offsets([tp]) == {tp: 2}
        errors = []

        class ObservePoll(KafkaConsumer):
            def poll(self, *args, **kwargs):
                try:
                    return super().poll(*args, **kwargs)
                except expected as exc:
                    errors.append(exc)
                    raise

        async def scenario(sessions):
            consumer = coordinator(service, topic, sessions, client_factory=ObservePoll)
            with pytest.raises(RuntimeError, match="Kafka delivery stopped"):
                await asyncio.wait_for(consumer.run(), 15)
            assert len(errors) == 1
            assert tp in errors[0].args[0]
            assert topic.offsets() == initial
            assert rows(0) == rejections() == []

        run(scenario)


def ownership(topic):
    (group,) = topic.broker.admin.describe_consumer_groups([support.GROUP])
    assert group.state == "Stable"
    return {
        member.client_id: set(member.member_assignment.partitions())
        for member in group.members
    }


@pytest.mark.parametrize("topic", [2], indirect=True)
def test_rebalance_transfers_uncommitted_work(
    service, topic, produce, run, rows, rejections, reading
):
    events = [reading, another(reading)]
    for partition, value in enumerate(events):
        assert produce(encode(value), partition).offset == 0

    async def scenario(sessions):
        started = set()
        revoked = set()
        both_durable = asyncio.Event()
        transferred = asyncio.Queue()
        release = asyncio.Event()

        async def first_owner(record, factory):
            result = await service.handle_record(record, factory)
            assert result.ack_eligible
            if record.partition not in started:
                started.add(record.partition)
                if len(started) == 2:
                    both_durable.set()
                try:
                    await asyncio.wait_for(asyncio.Event().wait(), 25)
                except asyncio.CancelledError:
                    revoked.add(record.partition)
                    raise
            return result

        async def new_owner(record, factory):
            transferred.put_nowait(record)
            await asyncio.wait_for(release.wait(), 25)
            return await service.handle_record(record, factory)

        async with support.delivery(
            topic,
            sessions,
            handler=first_owner,
            client_factory=partial(KafkaConsumer, client_id="first"),
        ) as committed:
            await asyncio.wait_for(both_durable.wait(), 10)
            assert ownership(topic) == {"first": set(topic.partitions)}
            assert topic.offsets() == {0: 0, 1: 0}
            originals = rows(2)
            assert {str(row["event_id"]) for row in originals} == {
                e["event_id"] for e in events
            }
            async with support.delivery(
                topic,
                sessions,
                handler=new_owner,
                client_factory=partial(KafkaConsumer, client_id="second"),
            ):
                try:
                    record = await asyncio.wait_for(transferred.get(), 15)
                    moved = record.partition
                    assert record.offset == 0 and record.value == encode(events[moved])
                    assert ownership(topic) == {
                        "first": {topic.partitions[1 - moved]},
                        "second": {topic.partitions[moved]},
                    }
                    await committed({moved: 0, 1 - moved: 1})
                    assert moved in revoked
                finally:
                    release.set()
                await committed({0: 1, 1: 1})
        assert rows(2) == originals
        assert rejections() == []

    run(scenario)


@pytest.mark.parametrize("topic", [2], indirect=True)
def test_pause_resume_and_buffer_bound(
    service, topic, produce, run, rows, reading, rejections
):
    blocked = [another(reading) for _ in range(8)]
    healthy = [another(reading) for _ in range(4)]
    for value in blocked[:2]:
        produce(encode(value), 0)
    limit = 3
    tp = topic.partitions[0]
    pending = set()
    sizes = []
    resumed = []

    async def scenario(sessions):
        loop = asyncio.get_running_loop()
        paused = asyncio.Event()
        entered = asyncio.Event()
        release = asyncio.Event()

        class ObserveBuffer(KafkaConsumer):
            # Only the owner thread observes the real client's poll/commit boundary.
            def poll(self, *args, **kwargs):
                batch = super().poll(*args, **kwargs)
                for partition, records in batch.items():
                    for record in records:
                        assert (partition, record.offset) not in pending
                        pending.add((partition, record.offset))
                sizes.append(len(pending))
                return batch

            def commit(self, offsets, **kwargs):
                super().commit(offsets=offsets, **kwargs)
                for partition, position in offsets.items():
                    pending.remove((partition, position.offset - 1))

            def pause(self, *partitions):
                super().pause(*partitions)
                if tp in self.paused():
                    loop.call_soon_threadsafe(paused.set)

            def resume(self, *partitions):
                super().resume(*partitions)
                if tp in partitions and tp not in self.paused():
                    resumed.append(tp)

        async def hold_head(record, factory):
            if record.partition == 0 and record.offset == 0:
                entered.set()
                await asyncio.wait_for(release.wait(), 25)
            return await service.handle_record(record, factory)

        async with support.delivery(
            topic,
            sessions,
            handler=hold_head,
            client_factory=ObserveBuffer,
            concurrency=2,
            max_buffered=limit,
        ) as committed:
            try:
                await asyncio.wait_for(
                    asyncio.gather(entered.wait(), paused.wait()), 10
                )
                for value in blocked[2:]:
                    produce(encode(value), 0)
                for value in healthy:
                    produce(encode(value), 1)
                await committed({0: 0, 1: len(healthy)})
                assert_alerts(rows, *healthy)
                assert not resumed
            finally:
                release.set()
            await committed({0: len(blocked), 1: len(healthy)})
        assert resumed
        assert max(sizes) == limit and not pending
        assert_alerts(rows, *healthy, *blocked)
        assert rejections() == []

    run(scenario)


def test_graceful_stop_drains_head_and_replays_suffix(
    service, topic, produce, run, rows, reading, rejections
):
    events = [reading, another(reading), another(reading)]
    for value in events:
        tail = produce(encode(value))
    fetched = []

    class ObserveBatch(KafkaConsumer):
        def poll(self, *args, **kwargs):
            batch = super().poll(*args, **kwargs)
            fetched.extend(r.offset for r in batch.get(topic.partitions[0], []))
            return batch

    async def scenario(sessions):
        entered, release = asyncio.Event(), asyncio.Event()
        handled = []

        async def gate(record, factory):
            handled.append(record.offset)
            entered.set()
            await asyncio.wait_for(release.wait(), 15)
            return await service.handle_record(record, factory)

        first = coordinator(
            service, topic, sessions, handler=gate, client_factory=ObserveBatch
        )
        async with running(first) as task:
            await asyncio.wait_for(entered.wait(), 10)
            assert topic.offsets() == {0: 0} and rows(0) == []
            stop = asyncio.create_task(first.stop())
            await asyncio.sleep(0)
            assert not stop.done()
            release.set()
            assert await asyncio.wait_for(stop, 7)
            await asyncio.wait_for(task, 2)
        assert fetched == [0, 1, 2] and handled == [0]
        assert topic.offsets() == {0: 1}
        assert_alerts(rows, reading)
        async with support.delivery(topic, sessions, handler=gate) as committed:
            await committed({0: tail.offset + 1})
        assert handled == [0, 1, 2]
        assert_alerts(rows, *events)
        assert rejections() == []

    run(scenario)


def test_lost_commit_response(service, topic, produce, run, rows, reading, rejections):
    """Hybrid: hide a real successful commit from the coordinator once."""
    head = produce(encode(reading))
    following = another(reading)
    tail = produce(encode(following))

    async def scenario(sessions):
        loop = asyncio.get_running_loop()
        retry = asyncio.Event()
        release = threading.Event()
        commits, handled = [], []

        class LoseResponse(KafkaConsumer):
            def commit(self, offsets, **kwargs):
                position = offsets[topic.partitions[0]].offset
                commits.append(position)
                if len(commits) == 2:
                    loop.call_soon_threadsafe(retry.set)
                    if not release.wait(timeout=10):
                        raise AssertionError("Timed out observing the first commit")
                super().commit(offsets=offsets, **kwargs)
                if len(commits) == 1:
                    raise KafkaTimeoutError("Synthetic lost response")

        async def observe(record, factory):
            handled.append(record.offset)
            return await service.handle_record(record, factory)

        async with support.delivery(
            topic, sessions, handler=observe, client_factory=LoseResponse
        ) as committed:
            try:
                await asyncio.wait_for(retry.wait(), 12)
                assert topic.offsets() == {0: head.offset + 1}
                assert_alerts(rows, reading)
                assert handled == [head.offset]
            finally:
                release.set()
            await committed({0: tail.offset + 1})
        assert commits == [head.offset + 1, head.offset + 1, tail.offset + 1]
        assert handled == [head.offset, tail.offset]
        assert_alerts(rows, reading, following)
        assert rejections() == []

    run(scenario)
