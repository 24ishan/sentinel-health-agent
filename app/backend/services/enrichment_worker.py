"""Bounded enrichment orchestration. No startup, database or Kafka side effects."""

import asyncio
import logging
import math
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields
from datetime import timedelta
from typing import TypeVar

from asyncpg import InterfaceError, PostgresError
from sqlalchemy.exc import SQLAlchemyError

from app.backend.model_gateway.budget import model_budget
from app.backend.services.alert_enrichment import (
    AlertEnrichment,
    GeneratedAdvice,
    PermanentFailure,
    RetryableFailure,
)
from app.backend.services.enrichment_store import (
    ClaimedJob,
    EnrichmentStore,
    ErrorCode,
    Finalization,
    StoreFailure,
)

logger = logging.getLogger("sentinel_health_agent.enrichment")
T = TypeVar("T")
_DB_ERRORS = (OSError, SQLAlchemyError, InterfaceError, PostgresError)


@dataclass(frozen=True, slots=True)
class WorkerSettings:
    """Provisional tuning. All durations are seconds.

    Allow 15s per store call (the driver command timeout is 10s), including
    pool checkout. Vector setup gets 30s for connection and schema discovery.
    Each close gets one database budget. Timeouts require cooperative cleanup.
    """

    max_attempts: int = 5
    lease_seconds: float = 180.0
    generation_timeout: float = 90.0
    concurrency: int = 2
    idle_interval: float = 1.0
    retry_base: float = 15.0
    retry_cap: float = 300.0
    maintenance_interval: float = 10.0
    maintenance_limit: int = 100
    drain_timeout: float = 30.0
    database_timeout: float = 15.0
    initialization_timeout: float = 30.0

    def __post_init__(self) -> None:
        for setting in fields(self):
            value = getattr(self, setting.name)
            if setting.type is int:
                valid = type(value) is int and value > 0
            else:
                valid = (
                    type(value) in (int, float) and math.isfinite(value) and value > 0
                )
            if not valid:
                raise ValueError(f"Invalid worker setting: {setting.name}")
        if self.retry_base > self.retry_cap:
            raise ValueError("Retry base exceeds cap")
        if self.retry_base < 1e-6 or self.retry_cap >= timedelta.max.total_seconds():
            raise ValueError("Retry delay outside timedelta range")
        if self.lease_seconds >= timedelta.max.total_seconds():
            raise ValueError("Lease outside timedelta range")
        # Reserve time for the claim commit, finalization and scheduler overhead.
        if self.lease_seconds < self.generation_timeout + 2 * self.database_timeout + 5:
            raise ValueError("Insufficient lease margin for database operations")


async def _wait(stop: asyncio.Event, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            await stop.wait()
    except TimeoutError:
        pass


class EnrichmentWorker:
    """One fixed slot per claim/generation/finalization and one maintenance loop."""

    def __init__(
        self,
        store: EnrichmentStore,
        generator: AlertEnrichment,
        settings: WorkerSettings,
        *,
        wait: Callable[[asyncio.Event, float], Awaitable[None]] = _wait,
        uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.store = store
        self.generator = generator
        self.settings = settings
        self._wait = wait
        self._uniform = uniform

    def retry_delay(self, attempts: int) -> timedelta:
        """Jitter down by at most 20%, including at the cap."""
        base, cap = self.settings.retry_base, self.settings.retry_cap
        # Saturate without constructing an unbounded power for a persisted count.
        exponent = attempts - 1
        if exponent >= math.log2(cap) - math.log2(base):
            delay = cap
        else:
            delay = min(cap, math.ldexp(base, exponent))
        return timedelta(seconds=self._uniform(0.8 * delay, delay))

    async def _database(self, operation: Awaitable[T]) -> T | StoreFailure:
        try:
            async with asyncio.timeout(self.settings.database_timeout):
                return await operation
        except _DB_ERRORS:
            # Includes local deadline expiry. A write may have committed.
            return StoreFailure.DB_FAILURE

    async def _process(self, job: ClaimedJob) -> Finalization | StoreFailure:
        try:
            async with model_budget(self.settings.generation_timeout):
                outcome = await self.generator.generate(job)
        except TimeoutError:
            outcome = RetryableFailure(ErrorCode.TIMEOUT)

        if isinstance(outcome, GeneratedAdvice):
            write = self.store.complete(job, outcome.advice)
        elif isinstance(outcome, RetryableFailure):
            delay = self.retry_delay(job.attempts)
            write = self.store.retry(job, outcome.code, delay)
        elif isinstance(outcome, PermanentFailure):
            write = self.store.fail(job, outcome.code)
        else:
            raise TypeError("Unexpected generation outcome")
        return await self._database(write)

    async def _slot(self, stop: asyncio.Event) -> None:
        cooldown = 1.0
        while not stop.is_set():
            job = await self._database(self.store.claim())
            if job is None:
                cooldown = 1.0
                idle = self.settings.idle_interval
                await self._wait(stop, self._uniform(0.9 * idle, 1.1 * idle))
                continue
            if job is StoreFailure.DB_FAILURE:
                logger.warning("Enrichment claim database outcome uncertain")
            elif isinstance(job, ClaimedJob):
                logger.info("Enrichment claim confirmed")
                if stop.is_set():
                    logger.info("Shutdown after claim; leaving lease for recovery")
                    return
                result = await self._process(job)
                if isinstance(result, Finalization):
                    logger.info("Enrichment finalization %s", result.name)
                    cooldown = 1.0
                    await asyncio.sleep(0)
                    continue
                if result is not StoreFailure.DB_FAILURE:
                    raise TypeError("Unexpected finalization outcome")
                logger.warning("Enrichment finalization database outcome uncertain")
            else:
                raise TypeError("Unexpected claim outcome")
            # No compensating write or local replay of an uncertain operation.
            await self._wait(stop, cooldown)
            cooldown = min(10.0, cooldown * 2)

    async def _maintain(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            count = await self._database(
                self.store.terminalize_exhausted(limit=self.settings.maintenance_limit)
            )
            if count is StoreFailure.DB_FAILURE:
                logger.warning("Enrichment maintenance database outcome uncertain")
            elif type(count) is int:
                logger.info("Enrichment maintenance terminalized %d", count)
            else:
                raise TypeError("Unexpected maintenance outcome")
            await self._wait(stop, self.settings.maintenance_interval)

    async def _initialize(
        self, stop: asyncio.Event, initialize: Callable[[], Awaitable[None]]
    ) -> None:
        delay = 1.0
        while not stop.is_set():
            try:
                async with asyncio.timeout(self.settings.initialization_timeout):
                    await initialize()
                return
            except (*_DB_ERRORS, RuntimeError) as exc:
                # MedicalRAG wraps initialization errors. Retry known operational
                # causes only, so unexpected errors still reach the supervisor.
                if isinstance(exc, RuntimeError) and not isinstance(
                    exc.__cause__, _DB_ERRORS
                ):
                    raise
                logger.warning("Enrichment initialization failed; retrying")
                await self._wait(stop, delay)
                delay = min(30.0, delay * 2)

    async def run(
        self, stop: asyncio.Event, initialize: Callable[[], Awaitable[None]]
    ) -> None:
        """A stop request drains active slots. External cancellation aborts them.

        TaskGroup joins every child before the caller closes shared resources.
        Unexpected exceptions cancel sibling tasks and reach the process boundary.
        """
        async with asyncio.TaskGroup() as group:
            stopped = group.create_task(stop.wait())
            ready = group.create_task(self._initialize(stop, initialize))
            await asyncio.wait((ready, stopped), return_when=asyncio.FIRST_COMPLETED)
            if stop.is_set():
                ready.cancel()
                return
            ready.result()
            logger.info("Enrichment worker ready")
            tasks = [
                group.create_task(self._slot(stop))
                for _ in range(self.settings.concurrency)
            ]
            tasks.append(group.create_task(self._maintain(stop)))
            done, _ = await asyncio.wait(
                [*tasks, stopped], return_when=asyncio.FIRST_COMPLETED
            )
            if not stop.is_set():
                # A child cancelled independently must not silently reduce capacity.
                for task in done:
                    task.result()
                raise RuntimeError("Enrichment task exited unexpectedly")
            logger.info("Draining enrichment worker")
            _, pending = await asyncio.wait(tasks, timeout=self.settings.drain_timeout)
            if pending:
                logger.warning("Enrichment drain deadline reached; cancelling tasks")
                for task in pending:
                    task.cancel()
