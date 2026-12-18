"""Kafka delivery coordinator. Only the dedicated owner touches Kafka."""

import asyncio
import logging
import math
import random
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field

from kafka import KafkaConsumer, OffsetAndMetadata, TopicPartition
from kafka.consumer.subscription_state import ConsumerRebalanceListener
from kafka.errors import KafkaError

from app.backend.services.durable_kafka_consumer import (
    RawRecord,
    RecordOutcome,
    handle_record,
)

logger = logging.getLogger(__name__)


@dataclass(eq=False)
class _Assignment:
    """Object identity is a generation token, even for an immediate reassignment."""

    records: deque[RawRecord] = field(default_factory=deque)
    commit_offset: int | None = None
    revoked: threading.Event = field(default_factory=threading.Event)
    retry_at: float = 0
    failures: int = 0
    blocked: bool = False
    cleanup_timer: asyncio.TimerHandle | None = None  # application loop only

    def rewind(self, client, tp):
        if self.records:
            client.seek(tp, self.records[0].offset)
            self.records.clear()


class KafkaDeliveryCoordinator(ConsumerRebalanceListener):
    """One-shot coordinator. Run and stop on the application's asyncio loop.

    The executor owns assignment state, buffering and all consumer calls.
    A poll failure ends this run: restart with a new instance from broker
    offsets rather than guessing which local positions poll advanced.

    The payload limit is global. Separate replay metadata retains at most
    max_buffered offsets per topic partition seen with unconfirmed deliveries.
    This process cannot detect compacted/expired records known only to a
    previous process. Retention must cover outages and the whole retry window.

    Deployment prerequisite (Phase 9.1C.4): separately authorize, initialize
    and verify the group's starting offsets for every fresh-topic partition
    before startup. Every run requires valid committed positions. Missing or
    expired offsets require operator intervention, including after restart.
    """

    def __init__(
        self,
        session_factory,
        *,
        bootstrap_servers,
        topic: str,
        concurrency: int = 4,
        max_buffered: int = 32,
        client_factory=KafkaConsumer,
        handler=handle_record,
        clock=time.monotonic,
        jitter=random.uniform,
        shutdown_timeout: float = 5.0,
        handler_timeout: float = 30.0,
        cleanup_timeout: float = 2.0,
    ):
        if not isinstance(topic, str) or not topic.strip() or topic != topic.strip():
            raise ValueError("Explicit Kafka topic required")
        if (
            type(concurrency) is not int
            or type(max_buffered) is not int
            or not 1 <= concurrency <= max_buffered
            or any(
                not math.isfinite(t) or t <= 0
                for t in (handler_timeout, cleanup_timeout, shutdown_timeout)
            )
        ):
            raise ValueError("Invalid delivery limits")
        self._factory = client_factory
        self._config = dict(
            bootstrap_servers=bootstrap_servers,
            group_id="sentinel-alert-ingestion-v1",
            enable_auto_commit=False,
            value_deserializer=None,
            key_deserializer=None,
            auto_offset_reset="none",
            max_poll_interval_ms=300_000,
            max_poll_records=max_buffered,
        )
        self._topic = topic
        self._unconfirmed: dict[TopicPartition, deque[int]] = {}
        self._reconcile: set[TopicPartition] = set()
        self._handler = handler
        self._sessions = session_factory
        self._limit = concurrency
        self._capacity = max_buffered
        self._clock = clock
        self._jitter = jitter
        self._timeout = shutdown_timeout
        self._handler_timeout = handler_timeout
        self._cleanup_timeout = cleanup_timeout
        self._deadline = None
        self._finished = None
        self._unsafe = None
        self._stop = threading.Event()
        self._abort = threading.Event()
        self._worker = None
        self._handlers: dict[_Assignment, asyncio.Task] = {}  # application loop only
        self._assigned: dict[TopicPartition, _Assignment] = {}
        self._jobs: dict[TopicPartition, tuple[_Assignment, Future]] = {}

    def on_partitions_revoked(self, revoked):
        for tp in revoked:
            self._reconcile.discard(tp)
            state = self._assigned.pop(tp, None)
            if state is not None:
                state.revoked.set()
                state.records.clear()
                self._loop.call_soon_threadsafe(self._cancel_handler, state)

    def on_partitions_assigned(self, assigned):
        # kafka-python's eager listener supplies the full new assignment.
        self.on_partitions_revoked(list(self._assigned))
        self._assigned = {tp: _Assignment() for tp in assigned}
        self._reconcile = self._unconfirmed.keys() & self._assigned.keys()

    def _remaining(self):
        if self._deadline is None:
            self._deadline = self._loop.time() + self._timeout
        return max(0, self._deadline - self._loop.time())

    async def run(self):
        if self._worker is not None or self._stop.is_set():
            raise RuntimeError("Coordinator already started or stopped")
        self._loop = asyncio.get_running_loop()
        self._finished = self._loop.create_future()
        self._unsafe = self._loop.create_future()
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kafka-owner")
        self._worker = self._loop.run_in_executor(executor, self._serve, self._loop)
        # A late owner error after a shutdown timeout must still be observed.
        self._worker.add_done_callback(self._observe_owner)
        success = False
        try:
            await asyncio.wait(
                (self._worker, self._unsafe), return_when=asyncio.FIRST_COMPLETED
            )
            if self._unsafe.done():
                raise RuntimeError(self._unsafe.result())
            self._worker.result()
            success = not self._abort.is_set() and not self._handlers
        finally:
            try:
                if not success:
                    self._abort_delivery()
                    # Never cancel the executor future. Only the owner can
                    # close the consumer, after any active Kafka call returns.
                    await asyncio.wait(
                        [self._worker, *self._handlers.values()],
                        timeout=min(self._remaining(), self._cleanup_timeout),
                    )
            finally:
                executor.shutdown(wait=False)
                self._finished.set_result(success)

    @staticmethod
    def _observe_owner(worker):
        if not worker.cancelled() and worker.exception() is not None:
            logger.error("Kafka owner failed")

    @property
    def is_quiescent(self) -> bool:
        """Check on the application loop after joining run(), even on failure.

        The owner may outlive the drain deadline. After abort, queued handlers
        cannot enter persistence, but already running handlers may still unwind.
        Quiescence alone does not imply a successful drain or consumer close.
        """
        owner = self._worker
        return (
            owner is None or (owner.done() and not owner.cancelled())
        ) and not self._handlers

    async def stop(self) -> bool:
        """True only after successful drain, handler termination and owner close."""
        self._stop.set()
        if self._finished is None:
            return True
        try:
            done, _ = await asyncio.wait([self._finished], timeout=self._remaining())
        except asyncio.CancelledError:
            self._abort_delivery()
            raise
        if not done:
            self._abort_delivery()
            if not self._unsafe.done():
                self._unsafe.set_result("Kafka shutdown deadline exceeded")
            logger.warning("Kafka drain deadline reached")
            return False
        return self._finished.result()

    def _abort_delivery(self):
        self._abort.set()
        for state in self._handlers:
            self._cancel_handler(state)

    def _cancel_handler(self, state):
        task = self._handlers.get(state)
        if task is None or state.cleanup_timer is not None:
            return
        # Do not inject a second cancellation into transaction rollback.
        if not task.cancelling():
            task.cancel()
        state.cleanup_timer = self._loop.call_later(
            self._cleanup_timeout, self._check_cleanup, task
        )

    def _check_cleanup(self, task):
        if not task.done() and not self._unsafe.done():
            self._abort.set()
            self._deadline = self._loop.time()
            self._unsafe.set_result("Kafka handler cleanup deadline exceeded")

    async def _handle(self, state, record):
        if self._abort.is_set() or state.revoked.is_set():
            raise asyncio.CancelledError()
        task = asyncio.current_task()
        self._handlers[state] = task
        expired = False

        def expire():
            nonlocal expired
            expired = True
            self._cancel_handler(state)

        deadline = self._loop.call_later(self._handler_timeout, expire)
        try:
            try:
                result = await self._handler(record, self._sessions)
            except asyncio.CancelledError:
                if expired:
                    return RecordOutcome.RETRY_DB_FAILURE
                raise
            if expired or task.cancelling():
                return RecordOutcome.RETRY_DB_FAILURE
            return result
        finally:
            deadline.cancel()
            if state.cleanup_timer is not None:
                state.cleanup_timer.cancel()
                # The assignment survives retries, but this timer belongs to one attempt.
                state.cleanup_timer = None
            del self._handlers[state]

    def _serve(self, loop):
        client = None
        try:
            client = self._factory(**self._config)
            client.subscribe(topics=[self._topic], listener=self)
            while not self._abort.is_set():
                self._collect(client)
                if self._abort.is_set():
                    break
                self._commit_one(client)
                if self._abort.is_set():
                    break
                if (
                    self._stop.is_set()
                    and not self._jobs
                    and not any(
                        state.commit_offset is not None
                        for state in self._assigned.values()
                    )
                ):
                    break
                if not self._stop.is_set():
                    self._dispatch(loop)
                self._poll(client)
        except Exception:
            raise RuntimeError(
                "Kafka delivery stopped; restart from committed offsets"
            ) from None
        finally:
            # Cancelling the concurrent Future would mark it done before
            # coroutine cleanup. Keep capacity reserved until the task exits.
            if self._jobs and not self._abort.is_set():
                self._abort.set()
                loop.call_soon_threadsafe(self._abort_delivery)
            self._jobs.clear()
            self._assigned.clear()
            if client is not None:
                try:
                    client.close(autocommit=False, timeout_ms=1000)
                except Exception:
                    raise RuntimeError("Kafka close failed") from None

    def _poll(self, client):
        # Unreturned fetches stay with Kafka. Pause every partition for which
        # we hold a batch, including its in-flight head, until it drains.
        free = self._capacity - sum(len(s.records) for s in self._assigned.values())
        # A revoked handler may still be completing on the application loop.
        for tp, (generation, _) in self._jobs.items():
            if self._assigned.get(tp) is not generation:
                generation.records.clear()
                free -= 1
        now = self._clock()
        paused = client.paused()
        hold = {
            tp
            for tp, state in self._assigned.items()
            if self._stop.is_set()
            or not free
            or state.records
            or state.blocked
            or state.commit_offset is not None
            or tp in self._jobs
            or state.retry_at > now
        }
        if hold - paused:
            client.pause(*(hold - paused))
        resume = (paused - hold) & self._assigned.keys()
        if resume:
            client.resume(*resume)
        batch = client.poll(timeout_ms=100, max_records=max(1, free))
        if self._stop.is_set() or self._abort.is_set():
            return
        for tp in self._reconcile:
            committed = client.committed(tp, timeout_ms=1000)
            if committed is None:
                raise RuntimeError("Missing committed position on reassignment")
            pending = self._unconfirmed[tp]
            while pending and pending[0] < committed:
                pending.popleft()
            if not pending:
                del self._unconfirmed[tp]
        self._reconcile.clear()
        for tp, records in batch.items():
            if not records:
                continue
            state = self._assigned.get(tp)
            if state is None:
                continue
            if state.records or state.blocked or state.commit_offset is not None:
                raise RuntimeError("Unexpected delivery on paused partition")
            # Track *every* delivered offset until a confirmed commit, including
            # records returned by a rebalance during a capacity-only poll.
            pending = self._unconfirmed.setdefault(tp, deque())
            for index, record in enumerate(records):
                if index == len(pending):
                    pending.append(record.offset)
                elif record.offset != pending[index]:
                    state.blocked = True
                    logger.error(
                        "Kafka replay mismatch on partition %d; intervention required",
                        tp.partition,
                    )
                    break
            if state.blocked:
                continue
            if not free or tp in self._jobs or state.retry_at > self._clock():
                client.seek(tp, records[0].offset)
                continue
            if len(records) > free:
                raise RuntimeError("Kafka poll exceeded requested capacity")
            state.records.extend(records)
            free -= len(records)

    def _dispatch(self, loop):
        for tp, state in list(self._assigned.items()):
            if (
                len(self._jobs) >= self._limit
                or self._stop.is_set()
                or self._abort.is_set()
            ):
                break
            if (
                not state.records
                or state.commit_offset is not None
                or tp in self._jobs
                or state.blocked
            ):
                continue
            future = asyncio.run_coroutine_threadsafe(
                self._handle(state, state.records[0]), loop
            )
            self._jobs[tp] = (state, future)
            # Round-robin across partitions, including when concurrency is one.
            self._assigned[tp] = self._assigned.pop(tp)

    def _backoff(self, state):
        ceiling = min(30.0, 0.5 * 2 ** min(state.failures, 6))
        state.failures += 1
        state.retry_at = self._clock() + self._jitter(ceiling / 2, ceiling)

    def _collect(self, client):
        for tp, (state, future) in list(self._jobs.items()):
            if not future.done():
                continue
            del self._jobs[tp]
            if self._assigned.get(tp) is not state:
                continue
            if future.cancelled():
                raise asyncio.CancelledError()
            result = future.result()
            if result is RecordOutcome.ACK_ELIGIBLE:
                state.commit_offset = state.records.popleft().offset + 1
                state.failures = 0
                state.retry_at = 0
            elif result is RecordOutcome.RETRY_DB_FAILURE:
                self._backoff(state)
                # Return the entire unresolved suffix to Kafka. This frees the
                # buffer for healthy partitions even if this batch filled it.
                state.rewind(client, tp)
            else:
                state.blocked = True
                state.records.clear()
                logger.error(
                    "Kafka partition %d blocked; intervention required", tp.partition
                )

    def _commit_one(self, client):
        # One bounded commit per poll, never the implicit fetched positions.
        for tp, state in self._assigned.items():
            if state.commit_offset is None or state.retry_at > self._clock():
                continue
            offsets = {tp: OffsetAndMetadata(state.commit_offset, "", -1)}
            try:
                client.commit(offsets=offsets, timeout_ms=1000)
            except (KafkaError, OSError):
                state.rewind(client, tp)
                self._backoff(state)
                logger.warning(
                    "Kafka commit unconfirmed for partition %d", tp.partition
                )
                return
            self._unconfirmed[tp].popleft()
            if not self._unconfirmed[tp]:
                del self._unconfirmed[tp]
            state.commit_offset = None
            state.failures = 0
            return
