"""Offline delivery tests with a position-aware synchronous Kafka client."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from kafka import OffsetAndMetadata, TopicPartition
from kafka.errors import (
    KafkaTimeoutError,
    NoOffsetForPartitionError,
    OffsetOutOfRangeError,
)

A, B, C = (TopicPartition("synthetic-new", i) for i in range(3))


@pytest.fixture(scope="module")
def delivery():
    with patch("dotenv.load_dotenv"):
        from app.backend.services import kafka_delivery

    return kafka_delivery


class Broker:
    """Model poll advancing local positions separately from confirmed commits."""

    def __init__(self, streams):
        self.streams = streams
        self.positions = {}
        # A strictly configured group needs an existing position on every
        # assigned partition. Keep broker state separate from this run's writes.
        self.group_offsets = dict.fromkeys(streams, 0)
        self.log_start = dict.fromkeys(streams, 0)
        self.confirmed = {}
        self.lose_response = False
        self.close_error = False
        self.calls = []
        self.batches = []
        self.commits = []
        self.fail_commits = 0
        self.rebalance = None
        self.poll_error = False
        self.pauses = set()
        self.polls = 0
        self.closed = False
        self.polling = False
        self.poll_gate = threading.Event()
        self.poll_blocked = threading.Event()
        self.poll_gate.set()
        self.now = 0.0
        self.delays = []

    def jitter(self, low, high):
        self.delays.append((low, high))
        return high

    def log(self, op, *args):
        self.calls.append((op, threading.get_ident(), *args))

    def create(self, **config):
        self.log("create")
        self.config = config
        return self

    def subscribe(self, *, topics, listener):
        self.log("subscribe", topics)
        self.listener = listener
        self.rebalance = list(self.streams)

    def paused(self):
        self.log("paused")
        return self.pauses.copy()

    def pause(self, *tps):
        self.log("pause", tps)
        self.pauses.update(tps)

    def resume(self, *tps):
        self.log("resume", tps)
        self.pauses.difference_update(tps)

    def seek(self, tp, offset):
        self.log("seek", tp, offset)
        self.positions[tp] = offset

    def committed(self, tp, *, timeout_ms):
        self.log("committed", tp)
        return self.group_offsets.get(tp)

    def seek_to_beginning(self, *tps):
        self.log("beginning", set(tps))
        for tp in tps:
            self.positions[tp] = self.log_start[tp]

    def poll(self, *, timeout_ms, max_records):
        self.log("poll", timeout_ms, max_records)
        self.polling = True
        try:
            if not self.poll_gate.is_set():
                self.poll_blocked.set()
            assert self.poll_gate.wait(2)
            if self.poll_error:
                raise KafkaTimeoutError("private detail")
            if self.rebalance is not None:
                assigned = self.rebalance
                self.rebalance = None
                self.listener.on_partitions_revoked(set(self.positions))
                self.pauses.clear()
                self.positions = {tp: self.group_offsets.get(tp) for tp in assigned}
                self.listener.on_partitions_assigned(set(assigned))
                self.log("assigned", assigned)
            missing = {
                tp for tp, position in self.positions.items() if position is None
            }
            if missing:
                assert self.config["auto_offset_reset"] == "none"
                raise NoOffsetForPartitionError(missing)
            batch = {}
            for tp in self.positions:
                if tp in self.pauses:
                    continue
                if self.positions[tp] < self.log_start[tp]:
                    assert self.config["auto_offset_reset"] == "none"
                    raise OffsetOutOfRangeError({tp: self.positions[tp]})
                for offset in self.streams[tp]:
                    if offset < self.positions[tp] or max_records == 0:
                        continue
                    batch.setdefault(tp, []).append(
                        SimpleNamespace(
                            topic=tp.topic,
                            partition=tp.partition,
                            offset=offset,
                            value=b"private payload",
                        )
                    )
                    self.positions[tp] = offset + 1
                    max_records -= 1
            if batch:
                self.batches.append(
                    {tp: [r.offset for r in records] for tp, records in batch.items()}
                )
            else:
                threading.Event().wait(0.003)
            self.polls += 1
            return batch
        finally:
            self.polling = False

    def commit(self, *, offsets, timeout_ms):
        self.log("commit", offsets, timeout_ms)
        assert 0 < timeout_ms < self.config["max_poll_interval_ms"]
        ((tp, next_offset),) = offsets.items()
        assert next_offset == OffsetAndMetadata(next_offset.offset, "", -1)
        self.commits.append((tp, next_offset.offset))
        if self.fail_commits:
            self.fail_commits -= 1
            raise KafkaTimeoutError("private detail")
        self.group_offsets[tp] = next_offset.offset
        if self.lose_response:
            self.lose_response = False
            raise KafkaTimeoutError("lost response")
        self.confirmed[tp] = next_offset.offset

    def close(self, *, autocommit, timeout_ms):
        self.log("close", autocommit, self.polling)
        if self.close_error:
            raise KafkaTimeoutError("private detail")
        self.closed = True


async def until(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.001)


def coordinator(delivery, broker, handler, **kwargs):
    return delivery.KafkaDeliveryCoordinator(
        "sessions",
        topic=A.topic,
        bootstrap_servers="offline.invalid:9092",
        client_factory=broker.create,
        handler=handler,
        clock=lambda: broker.now,
        jitter=broker.jitter,
        **kwargs,
    )


async def finish(consumer, task):
    assert await consumer.stop()
    await task


def test_configuration_thread_ownership_batches_and_offset_gaps(delivery):
    async def scenario():
        broker = Broker({A: [3, 9, 14]})
        processed = []
        loop = asyncio.get_running_loop()

        async def handle(record, sessions):
            assert asyncio.get_running_loop() is loop
            assert sessions == "sessions"
            processed.append(record.offset)
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.confirmed.get(A) == 15)
        await finish(consumer, task)
        assert broker.batches == [{A: [3, 9, 14]}]
        assert processed == [3, 9, 14]
        assert broker.commits == [(A, 4), (A, 10), (A, 15)]
        config = broker.config
        assert config["group_id"] == "sentinel-alert-ingestion-v1"
        assert config["auto_offset_reset"] == "none"
        assert not any(c[0] == "beginning" for c in broker.calls)
        assert config["value_deserializer"] is config["key_deserializer"] is None
        assert config["enable_auto_commit"] is False
        assert config["max_poll_interval_ms"] == 300_000
        assert broker.calls[1][2] == [A.topic]
        assert broker.calls[-1][2:] == (False, False)
        owners = {call[1] for call in broker.calls}
        assert len(owners) == 1 and threading.get_ident() not in owners

    asyncio.run(scenario())


@pytest.mark.parametrize("topic", [None, "", "  "])
def test_requires_explicit_topic(delivery, topic):
    with pytest.raises(ValueError):
        delivery.KafkaDeliveryCoordinator(
            None, bootstrap_servers="offline", topic=topic
        )


def test_bounded_buffer_concurrency_and_independent_progress(delivery):
    async def scenario():
        broker = Broker({A: [0, 5], B: [1], C: [10, 15]})
        gates = [asyncio.Event() for _ in range(3)]
        active = set()
        handled = []

        async def handle(record, _):
            p = record.partition
            assert p not in active and len(active) < 2
            active.add(p)
            handled.append((p, record.offset))
            await gates[p].wait()
            active.remove(p)
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle, concurrency=2, max_buffered=3)
        task = asyncio.create_task(consumer.run())
        await until(lambda: active == {0, 1} and broker.polls >= 4)
        assert broker.config["auto_offset_reset"] == "none"
        assert broker.batches == [{A: [0, 5], B: [1]}]
        assert broker.commits == []
        gates[1].set()
        await until(lambda: 2 in active)
        assert broker.batches[1] == {C: [10]}
        gates[2].set()
        await until(lambda: broker.confirmed.get(C) == 16)
        assert A not in broker.confirmed and (0, 5) not in handled
        gates[0].set()
        await until(lambda: broker.confirmed.get(A) == 6)
        await finish(consumer, task)
        assert broker.confirmed == {A: 6, B: 2, C: 16}

    asyncio.run(scenario())


def test_backoff_replays_unresolved_suffix_and_caps_jitter(delivery):
    async def scenario():
        broker = Broker({A: [2, 5, 9], B: [1]})
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            if record.offset == 5 and seen.count(5) <= 8:
                return delivery.RecordOutcome.RETRY_DB_FAILURE
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle, max_buffered=3, concurrency=1)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.confirmed.get(B) == 2 and len(broker.delays) == 1)
        for n, delay in enumerate([0.5, 1, 2, 4, 8, 16, 30, 30], 1):
            await until(lambda: len(broker.delays) == n and A in broker.pauses)
            assert broker.delays[-1] == (delay / 2, delay)
            before = broker.polls
            await until(lambda: broker.polls >= before + 2)
            assert seen.count(5) == n and 9 not in seen
            assert broker.confirmed[A] == 3
            broker.now += delay
        await until(lambda: broker.confirmed.get(A) == 10)
        await finish(consumer, task)
        assert seen.count(5) == 9 and seen.count(9) == 1
        assert [call[2:] for call in broker.calls if call[0] == "seek"] == [(A, 5)] * 8
        assert [offset for tp, offset in broker.commits if tp == A] == [3, 6, 10]

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome", ["REJECTION_CONFLICT", "UNSUPPORTED_PAYLOAD"])
def test_intervention_blocks_only_affected_partition(delivery, outcome):
    async def scenario():
        broker = Broker({A: [1, 3], B: [2]})
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            if record.partition == 0:
                return delivery.RecordOutcome[outcome]
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: B in broker.confirmed and broker.polls > 6)
        assert seen.count(1) == 1 and 3 not in seen and A in broker.pauses
        await finish(consumer, task)
        assert broker.commits == [(B, 3)]

    asyncio.run(scenario())


def test_uncertain_commit_retries_exact_offset_without_rehandling(delivery, caplog):
    async def scenario():
        broker = Broker({A: [7, 15]})
        broker.fail_commits = 1
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.delays and broker.polls > 5)
        assert seen == [7] and not broker.confirmed and broker.commits == [(A, 8)]
        broker.now = 1
        await until(lambda: broker.confirmed.get(A) == 16)
        await finish(consumer, task)
        assert seen == [7, 15]
        assert broker.commits == [(A, 8), (A, 8), (A, 16)]

    asyncio.run(scenario())
    assert "private detail" not in caplog.text


@pytest.mark.parametrize("reassigned", [False, True])
def test_discard_stale_completion_even_after_same_partition_reassignment(
    delivery, reassigned
):
    async def scenario():
        broker = Broker({A: [1, 5]})
        old, current = asyncio.Event(), asyncio.Event()
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            await (old if len(seen) == 1 else current).wait()
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: seen == [1])
        broker.rebalance = [A] if reassigned else []
        await until(lambda: sum(c[0] == "assigned" for c in broker.calls) == 2)
        old.set()
        before = broker.polls
        await until(lambda: broker.polls > before + 3)
        assert broker.commits == []
        if reassigned:
            await until(lambda: seen == [1, 1])
            current.set()
            await until(lambda: broker.confirmed.get(A) == 6)
            assert broker.commits == [(A, 2), (A, 6)]
        else:
            assert seen == [1]
        await finish(consumer, task)

    asyncio.run(scenario())


def test_revoke_drops_pending_commit_retry(delivery):
    async def scenario():
        broker = Broker({A: [10]})
        broker.fail_commits = 1

        async def handle(record, _):
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.delays)
        broker.rebalance = []
        await until(lambda: broker.positions == {})
        broker.now = 100
        before = broker.polls
        await until(lambda: broker.polls > before + 2)
        await finish(consumer, task)
        assert broker.commits == [(A, 11)]
        assert not broker.confirmed

    asyncio.run(scenario())


@pytest.mark.parametrize("replay", [[4], [1, 7]])
def test_missing_retry_offset_never_skipped(delivery, replay):
    async def scenario():
        broker = Broker({A: [1, 4]})
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            return delivery.RecordOutcome.RETRY_DB_FAILURE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.delays and A in broker.pauses)
        broker.streams[A] = replay
        broker.now = 100
        await until(lambda: len(broker.batches) == 2 and A in broker.pauses)
        await finish(consumer, task)
        assert seen == [1] and not broker.commits

    asyncio.run(scenario())


@pytest.mark.parametrize("source", ["poll", "handler"])
def test_unexpected_failure_stops_without_committing_or_leaking(
    delivery, caplog, source
):
    async def scenario():
        broker = Broker({A: [1, 3]})
        broker.poll_error = source == "poll"

        async def handle(record, _):
            raise RuntimeError("private detail")

        consumer = coordinator(delivery, broker, handle)
        with pytest.raises(RuntimeError, match="restart from committed offsets") as exc:
            await asyncio.wait_for(consumer.run(), timeout=2)
        assert "private" not in str(exc.value)
        assert "private" not in caplog.text
        assert not broker.commits and broker.closed

    asyncio.run(scenario())


def test_graceful_stop_drains_only_inflight_head(delivery):
    async def scenario():
        broker = Broker({A: [2, 4, 7]})
        seen = []
        gate = asyncio.Event()

        async def handle(record, _):
            seen.append(record.offset)
            await gate.wait()
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: seen)
        stopping = asyncio.create_task(consumer.stop())
        await asyncio.sleep(0)
        gate.set()
        assert await stopping
        await task
        assert consumer.is_quiescent
        assert seen == [2] and broker.commits == [(A, 3)]
        assert broker.calls[-1][2:] == (False, False)

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [False, True], ids=["drain-timeout", "cancel-run"])
def test_abort_cancels_unfinished_work_without_commit(delivery, cancel):
    async def scenario():
        broker = Broker({A: [0]})
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def handle(record, _):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        consumer = coordinator(delivery, broker, handle, shutdown_timeout=0.05)
        task = asyncio.create_task(consumer.run())
        await asyncio.wait_for(started.wait(), timeout=2)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert not await consumer.stop()
            with pytest.raises(RuntimeError, match="shutdown deadline"):
                await asyncio.wait_for(task, timeout=1)
        await asyncio.wait_for(cancelled.wait(), timeout=1)
        await until(lambda: broker.closed)
        assert broker.closed and not broker.commits

    asyncio.run(scenario())


def test_cancel_during_blocking_poll_closes_only_after_poll_returns(delivery):
    async def scenario():
        broker = Broker({A: [0]})
        broker.poll_gate.clear()
        consumer = coordinator(delivery, broker, None, shutdown_timeout=0.05)
        task = asyncio.create_task(consumer.run())
        try:
            await until(lambda: broker.polling)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=1)
            assert broker.polling and not broker.closed
        finally:
            broker.poll_gate.set()
        await until(lambda: broker.closed)
        assert broker.calls[-1][2:] == (False, False)
        assert len({call[1] for call in broker.calls}) == 1
        assert not broker.commits

    asyncio.run(scenario())


def test_handler_cancellation_propagates(delivery):
    async def scenario():
        broker = Broker({A: [0, 1]})

        async def handle(record, _):
            raise asyncio.CancelledError()

        consumer = coordinator(delivery, broker, handle)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(consumer.run(), timeout=2)
        assert broker.closed and not broker.commits

    asyncio.run(scenario())


def test_full_batch_backoff_frees_capacity_for_healthy_partition(delivery):
    async def scenario():
        broker = Broker({A: [1, 8], B: [10]})

        async def handle(record, _):
            if record.partition == A.partition:
                return delivery.RecordOutcome.RETRY_DB_FAILURE
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle, concurrency=1, max_buffered=2)
        task = asyncio.create_task(consumer.run())
        await until(lambda: B in broker.confirmed)
        await finish(consumer, task)
        assert broker.now == 0 and len(broker.delays) == 1
        assert broker.batches == [{A: [1, 8]}, {B: [10]}]
        assert broker.commits == [(B, 11)]

    asyncio.run(scenario())


def test_cancelled_stop_interrupts_handler_even_while_owner_in_poll(delivery):
    async def scenario():
        broker = Broker({A: [10]})
        interrupted = asyncio.Event()

        async def handle(record, _):
            broker.poll_gate.clear()
            try:
                await asyncio.Event().wait()
            finally:
                interrupted.set()

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        try:
            await until(broker.poll_blocked.is_set)
            stopping = asyncio.create_task(consumer.stop())
            await asyncio.sleep(0)
            stopping.cancel()
            with pytest.raises(asyncio.CancelledError):
                await stopping
            await asyncio.wait_for(interrupted.wait(), timeout=1)
            assert not broker.closed
        finally:
            broker.poll_gate.set()
        await asyncio.wait_for(task, timeout=1)
        assert broker.closed and not broker.commits

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "replacement", [A, B], ids=["same-partition", "healthy-partition"]
)
def test_revocation_reserves_capacity_until_real_cleanup(delivery, replacement):
    async def scenario():
        broker = Broker({A: [1], B: [9]})
        started, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        seen = []

        async def handle(record, _):
            seen.append(record.partition)
            if len(seen) == 1:
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaning.set()
                    await release.wait()
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle, concurrency=1, max_buffered=1)
        task = asyncio.create_task(consumer.run())
        await asyncio.wait_for(started.wait(), timeout=2)
        broker.rebalance = [replacement]
        await asyncio.wait_for(cleaning.wait(), timeout=2)
        before = broker.polls
        await until(lambda: broker.polls > before + 4)
        assert seen == [0] and not broker.commits
        release.set()
        await until(lambda: replacement in broker.confirmed)
        await finish(consumer, task)
        assert seen == [0, replacement.partition]
        assert broker.commits == [(replacement, broker.streams[replacement][0] + 1)]

    asyncio.run(scenario())


def test_handler_deadline_retries_only_after_rollback(delivery):
    async def scenario():
        broker = Broker({A: [4, 8]})
        seen = []
        cleaned = asyncio.Event()

        async def handle(record, _):
            seen.append(record.offset)
            if len(seen) == 1:
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0.01)
                    cleaned.set()
            assert cleaned.is_set()
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle, handler_timeout=0.05)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.delays)
        assert cleaned.is_set() and not broker.commits
        broker.now = 1
        await until(lambda: broker.confirmed.get(A) == 9)
        await finish(consumer, task)
        assert seen == [4, 4, 8]

    asyncio.run(scenario())


def test_stalled_revocation_cleanup_fails_without_reusing_capacity(delivery):
    async def scenario():
        broker = Broker({A: [1], B: [2]})
        release, exited = asyncio.Event(), asyncio.Event()
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            try:
                await asyncio.Event().wait()
            finally:
                await release.wait()
                exited.set()

        consumer = coordinator(
            delivery,
            broker,
            handle,
            concurrency=1,
            max_buffered=1,
            cleanup_timeout=0.05,
        )
        task = asyncio.create_task(consumer.run())
        try:
            await until(lambda: seen)
            broker.rebalance = [B]
            with pytest.raises(RuntimeError, match="cleanup deadline"):
                await asyncio.wait_for(task, timeout=1)
            assert not await consumer.stop()
            await until(lambda: broker.closed)
            assert not consumer.is_quiescent
            assert seen == [1] and not broker.commits and not exited.is_set()
        finally:
            release.set()
            await asyncio.wait_for(exited.wait(), timeout=1)

    asyncio.run(scenario())


def test_failed_owner_waits_for_transaction_cleanup_and_stop_reports_failure(delivery):
    async def scenario():
        broker = Broker({A: [1]})
        started, cleaning, release, exited = [asyncio.Event() for _ in range(4)]

        async def handle(record, _):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
                exited.set()

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await asyncio.wait_for(started.wait(), timeout=1)
        broker.poll_error = True
        await asyncio.wait_for(cleaning.wait(), timeout=1)
        await until(lambda: broker.closed)
        stopped = asyncio.create_task(consumer.stop())
        await asyncio.sleep(0.01)
        assert not stopped.done() and not task.done()
        release.set()
        assert not await stopped
        with pytest.raises(RuntimeError, match="restart from committed offsets"):
            await task
        assert exited.is_set() and not broker.commits

    asyncio.run(scenario())


def test_close_failure_is_not_a_successful_shutdown(delivery, caplog):
    async def scenario():
        broker = Broker({A: []})
        broker.close_error = True
        consumer = coordinator(delivery, broker, None)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.polls)
        assert not await consumer.stop()
        with pytest.raises(RuntimeError, match="close failed"):
            await task
        assert "private detail" not in caplog.text
        assert not await consumer.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("applied", [True, False], ids=["lost-response", "not-applied"])
def test_same_partition_reassignment_reconciles_uncertain_commit(delivery, applied):
    async def scenario():
        broker = Broker({A: [3, 9, 18]})
        broker.lose_response = applied
        broker.fail_commits = int(not applied)
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.delays)
        assert not broker.confirmed and seen == [3]
        assert broker.group_offsets[A] == (4 if applied else 0)
        broker.rebalance = [A]
        await until(lambda: broker.confirmed.get(A) == 19)
        await finish(consumer, task)
        assert seen == ([3, 9, 18] if applied else [3, 3, 9, 18])
        assert broker.commits == [(A, offset + 1) for offset in seen]
        assert [call[2] for call in broker.calls if call[0] == "committed"] == [A]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "advanced", [False, True], ids=["retention-gap", "confirmed-progress"]
)
def test_pending_delivery_survives_local_generations(delivery, advanced):
    async def scenario():
        broker = Broker({A: [1, 4, 10]})
        broker.group_offsets[A] = 1
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            if record.offset == 1:
                return delivery.RecordOutcome.RETRY_DB_FAILURE
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.delays and A in broker.pauses)
        broker.rebalance = []
        await until(lambda: not broker.positions)
        # Simulate a missing delivered record while allowing legitimate numerical gaps.
        broker.streams[A] = [4, 10]
        if advanced:
            broker.group_offsets[A] = 2
        broker.rebalance = [A]
        if advanced:
            await until(lambda: broker.confirmed.get(A) == 11)
            assert seen == [1, 4, 10]
            assert broker.commits == [(A, 5), (A, 11)]
        else:
            await until(lambda: len(broker.batches) == 2 and A in broker.pauses)
            assert seen == [1] and not broker.commits
        await finish(consumer, task)

    asyncio.run(scenario())


@pytest.mark.parametrize("missing", [True, False], ids=["missing", "expired"])
def test_missing_and_expired_positions_fail_closed(delivery, missing):
    async def scenario():
        broker = Broker({A: [9]})
        broker.log_start[A] = 7
        if missing:
            broker.group_offsets.clear()
        consumer = coordinator(delivery, broker, None)
        with pytest.raises(RuntimeError, match="restart from committed offsets"):
            await asyncio.wait_for(consumer.run(), timeout=1)
        assert broker.closed and not broker.commits and not broker.batches
        assert not any(call[0] == "beginning" for call in broker.calls)
        assert not await consumer.stop()

    asyncio.run(scenario())


def test_missing_position_on_reassignment_fails_closed(delivery):
    async def scenario():
        broker = Broker({A: [3]})

        async def handle(record, _):
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(delivery, broker, handle)
        task = asyncio.create_task(consumer.run())
        await until(lambda: A in broker.confirmed)
        broker.group_offsets.clear()
        broker.rebalance = [A]
        with pytest.raises(RuntimeError, match="restart from committed offsets"):
            await asyncio.wait_for(task, timeout=1)
        assert broker.commits == [(A, 4)]
        assert not any(c[0] == "beginning" for c in broker.calls)

    asyncio.run(scenario())


def test_stuck_poll_shares_one_shutdown_deadline(delivery):
    async def scenario():
        broker = Broker({A: []})
        broker.poll_gate.clear()
        consumer = coordinator(delivery, broker, None, shutdown_timeout=0.05)
        task = asyncio.create_task(consumer.run())
        try:
            await until(broker.poll_blocked.is_set)
            async with asyncio.timeout(1):
                assert not await consumer.stop()
                with pytest.raises(RuntimeError, match="shutdown deadline"):
                    await task
                assert not await consumer.stop()
            assert broker.polling and not broker.closed
            assert not consumer.is_quiescent
        finally:
            broker.poll_gate.set()
        await until(lambda: consumer.is_quiescent)
        assert broker.closed and broker.calls[-1][2:] == (False, False)
        assert not await consumer.stop()

    asyncio.run(scenario())


def test_deadline_bounds_cleanup_already_in_progress(delivery):
    async def scenario():
        broker = Broker({A: [1, 4]})
        release, exited = asyncio.Event(), asyncio.Event()

        async def handle(record, _):
            asyncio.current_task().cancel()
            try:
                await asyncio.sleep(0)
            finally:
                await release.wait()
                exited.set()

        consumer = coordinator(
            delivery, broker, handle, handler_timeout=0.05, cleanup_timeout=0.05
        )
        try:
            with pytest.raises(RuntimeError, match="cleanup deadline"):
                await asyncio.wait_for(consumer.run(), timeout=1)
            assert not exited.is_set() and not await consumer.stop()
            await until(lambda: broker.closed)
            assert not broker.commits
        finally:
            release.set()
            await asyncio.wait_for(exited.wait(), timeout=1)

    asyncio.run(scenario())


def test_consecutive_timeouts_get_independent_cleanup_timers(delivery):
    async def scenario():
        broker = Broker({A: [3, 9]})
        attempts, cleaned = [], []

        async def handle(record, _):
            attempts.append(record.offset)
            attempt = len(attempts)
            if attempt <= 2:
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0.01)
                    cleaned.append(attempt)
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(
            delivery, broker, handle, handler_timeout=0.05, cleanup_timeout=0.1
        )
        task = asyncio.create_task(consumer.run())
        for attempt in (1, 2):
            await until(lambda: len(broker.delays) == attempt)
            assert cleaned == list(range(1, attempt + 1))
            assert not broker.commits
            broker.now += 1
        await until(lambda: broker.confirmed.get(A) == 10)
        await finish(consumer, task)
        assert attempts == [3, 3, 3, 9]
        assert broker.commits == [(A, 4), (A, 10)]

    asyncio.run(scenario())


def test_revocation_cancels_retry_after_previous_timeout(delivery):
    async def scenario():
        broker = Broker({A: [1], B: []})
        retry, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        seen = []

        async def handle(record, _):
            seen.append(record.partition)
            if len(seen) == 1:
                await asyncio.Event().wait()
            if record.partition == A.partition:
                retry.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaning.set()
                    await release.wait()
            return delivery.RecordOutcome.ACK_ELIGIBLE

        consumer = coordinator(
            delivery,
            broker,
            handle,
            concurrency=1,
            max_buffered=1,
            handler_timeout=0.5,
            cleanup_timeout=0.1,
        )
        task = asyncio.create_task(consumer.run())
        await until(lambda: broker.delays)
        broker.now = 1
        await asyncio.wait_for(retry.wait(), timeout=1)
        broker.streams[B] = [8]
        broker.rebalance = [B]
        try:
            # Revocation must interrupt the retry before its own handler deadline.
            await asyncio.wait_for(cleaning.wait(), timeout=0.25)
            before = broker.polls
            await until(lambda: broker.polls > before + 2)
            assert seen == [0, 0] and not broker.commits
        finally:
            release.set()
        await until(lambda: broker.confirmed.get(B) == 9)
        await finish(consumer, task)
        assert seen == [0, 0, 1]
        assert broker.commits == [(B, 9)]

    asyncio.run(scenario())


def test_restart_after_group_offset_expiry_never_bootstraps(delivery):
    async def scenario():
        broker = Broker({A: [0]})
        seen = []

        async def handle(record, _):
            seen.append(record.offset)
            return delivery.RecordOutcome.ACK_ELIGIBLE

        first = coordinator(delivery, broker, handle)
        task = asyncio.create_task(first.run())
        await until(lambda: broker.confirmed.get(A) == 1)
        await finish(first, task)

        restarted = Broker({A: [9]})
        restarted.group_offsets.clear()
        restarted.log_start[A] = 9
        second = coordinator(delivery, restarted, handle)
        with pytest.raises(RuntimeError, match="restart from committed offsets"):
            await asyncio.wait_for(second.run(), timeout=1)
        assert restarted.config["group_id"] == broker.config["group_id"]
        assert restarted.config["auto_offset_reset"] == "none"
        assert not any(c[0] in ("beginning", "seek") for c in restarted.calls)
        assert restarted.closed and not restarted.commits and seen == [0]
        assert not await second.stop()

    asyncio.run(scenario())


def test_coordinator_rejects_legacy_bootstrap_flag(delivery):
    with pytest.raises(TypeError, match="fresh_topic"):
        coordinator(delivery, Broker({A: []}), None, fresh_topic=True)
