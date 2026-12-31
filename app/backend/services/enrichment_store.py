"""Short PostgreSQL transactions for durable alert enrichment.

Share one store per event loop. Each call owns its session. Only a returned
ClaimedJob authorizes work. DB_FAILURE includes an unknown commit outcome:
never infer rollback or issue a compensating failure write from it.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum, auto
from itertools import cycle
from uuid import UUID, uuid4

from sqlalchemy import DateTime, case, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.backend.services import attempts as tracking
from app.operations import AttemptDetails

_QUEUES = ("PENDING", "RETRY_PENDING", "PROCESSING")
_DB_ERRORS = (SQLAlchemyError, OSError)


class StoreFailure(Enum):
    DB_FAILURE = auto()


class Finalization(Enum):
    COMPLETED = "COMPLETED"
    RETRY_PENDING = "RETRY_PENDING"
    FAILED = "FAILED"
    OWNERSHIP_LOST = "OWNERSHIP_LOST"


class ErrorCode(Enum):
    """Closed vocabulary. Never persist exception text or model inputs."""

    TIMEOUT = "TIMEOUT"
    CONTEXT_UNAVAILABLE = "CONTEXT_UNAVAILABLE"
    PATIENT_MISSING = "PATIENT_MISSING"
    RETRIEVAL_FAILED = "RETRIEVAL_FAILED"
    INFERENCE_FAILED = "INFERENCE_FAILED"
    INVALID_ADVICE = "INVALID_ADVICE"
    ATTEMPTS_EXHAUSTED = "ATTEMPTS_EXHAUSTED"


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    alert_id: int
    event_id: UUID
    event_timestamp: datetime
    patient_id: str
    heart_rate: int
    status: str
    attempts: int
    lease_token: UUID
    lease_expires_at: datetime
    measurements: tracking.Measurements | None = field(
        default=None, compare=False, repr=False
    )


def _now():
    return func.clock_timestamp(type_=DateTime(timezone=True))


def _positive_count(value: int) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError("Expected a positive integer")


class EnrichmentStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        max_attempts: int,
        lease_duration: timedelta,
    ) -> None:
        from app.backend.models import ClinicalAlert

        _positive_count(max_attempts)
        if lease_duration <= timedelta(0):
            raise ValueError("Lease duration must be positive")
        self._sessions = session_factory
        self._alerts = ClinicalAlert.__table__
        self._tracing = False
        self._details = False
        self._max_attempts = max_attempts
        self._lease_duration = lease_duration
        self._claims = cycle(range(len(_QUEUES)))
        self._sweeps = cycle(range(len(_QUEUES)))

    async def enable_tracing(self, *, details=False):
        """Only during startup, before any claim. Missing schema aborts startup."""
        alerts = tracking.qualified_alerts(self._alerts)
        async with self._sessions() as session:
            await session.execute(select(tracking.ATTEMPTS).limit(0))
            if details:
                await session.execute(select(tracking.DETAILS).limit(0))
                await session.execute(select(tracking.HITS).limit(0))
        self._details = details
        self._alerts = alerts
        self._tracing = True

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        async with self._sessions.begin() as session:
            await session.connection(
                execution_options={"isolation_level": "READ COMMITTED"}
            )
            yield session

    def _candidates(self, state: str, *, exhausted: bool, limit: int):
        c = self._alerts.c
        attempts = c.enrichment_attempts
        budget = attempts >= self._max_attempts
        query = select(c.id).where(
            c.enrichment_status == state, budget if exhausted else ~budget
        )
        if state != "PENDING":
            due = c.next_retry_at if state == "RETRY_PENDING" else c.lease_expires_at
            query = query.where(due <= func.statement_timestamp()).order_by(due)
        return query.order_by(c.id).limit(limit).with_for_update(skip_locked=True)

    async def claim(self) -> ClaimedJob | StoreFailure | None:
        """Return None for no unlocked work. Rotate first choice on each call.

        Each queue gets first choice once per three calls on this instance.
        No global FIFO, fairness across restarts or guarantee for locked rows.
        """
        first = next(self._claims)
        c = self._alerts.c
        job = None
        try:
            async with self._transaction() as session:
                for state in _QUEUES[first:] + _QUEUES[:first]:
                    candidate = self._candidates(state, exhausted=False, limit=1)
                    alert_id = await session.scalar(candidate)
                    if alert_id is None:
                        continue
                    # The candidate lock stays held until transaction exit.
                    result = await session.execute(
                        update(self._alerts)
                        .where(c.id == alert_id)
                        .values(
                            enrichment_status="PROCESSING",
                            enrichment_attempts=c.enrichment_attempts + 1,
                            lease_token=uuid4(),
                            lease_expires_at=_now() + self._lease_duration,
                            next_retry_at=None,
                            last_error_code=None,
                            ai_advice=None,
                            enriched_at=None,
                        )
                        .returning(
                            c.id,
                            c.event_id,
                            c.event_timestamp,
                            c.patient_id,
                            c.heart_rate,
                            c.status,
                            c.enrichment_attempts,
                            c.lease_token,
                            c.lease_expires_at,
                        )
                    )
                    job = ClaimedJob(
                        *result.one(),
                        measurements=tracking.Measurements(
                            details=AttemptDetails(hits=[]) if self._details else None
                        )
                        if self._tracing
                        else None,
                    )
                    if self._tracing:
                        await tracking.begin(session, job)
                    break
        except _DB_ERRORS:
            return StoreFailure.DB_FAILURE
        return job

    async def terminalize_exhausted(self, *, limit: int) -> int | StoreFailure:
        """Separate maintenance pass. Call periodically even when claims succeed.

        Only due/expired or pending rows at budget are eligible. Bound the
        total locks and writes independently of the claim path.
        """
        _positive_count(limit)
        first = next(self._sweeps)
        c = self._alerts.c
        count = 0
        try:
            async with self._transaction() as session:
                for state in _QUEUES[first:] + _QUEUES[:first]:
                    candidates = self._candidates(
                        state, exhausted=True, limit=limit - count
                    )
                    ids = (await session.scalars(candidates)).all()
                    if ids:
                        result = await session.scalars(
                            update(self._alerts)
                            .where(c.id.in_(ids))
                            .values(
                                enrichment_status="FAILED",
                                last_error_code=ErrorCode.ATTEMPTS_EXHAUSTED.value,
                                lease_token=None,
                                lease_expires_at=None,
                                next_retry_at=None,
                            )
                            .returning(c.id)
                        )
                        changed = result.all()
                        if self._tracing and state == "PROCESSING" and changed:
                            await tracking.interrupt(session, changed)
                        count += len(changed)
                    if count == limit:
                        break
        except _DB_ERRORS:
            return StoreFailure.DB_FAILURE
        return count

    async def complete(
        self, job: ClaimedJob, advice: str
    ) -> Finalization | StoreFailure:
        if not isinstance(advice, str) or not advice.strip():
            raise ValueError("Nonblank advice required")
        return await self._finish(job, advice=advice)

    async def retry(
        self, job: ClaimedJob, code: ErrorCode, delay: timedelta
    ) -> Finalization | StoreFailure:
        """Schedule relative to database time, or fail on the last attempt."""
        if delay <= timedelta(0):
            raise ValueError("Retry delay must be positive")
        return await self._finish(job, code=code, delay=delay)

    async def fail(
        self, job: ClaimedJob, code: ErrorCode
    ) -> Finalization | StoreFailure:
        """Terminal failure is allowed on any owned attempt."""
        return await self._finish(job, code=code)

    async def _finish(
        self,
        job: ClaimedJob,
        *,
        advice: str | None = None,
        code: ErrorCode | None = None,
        delay: timedelta | None = None,
    ) -> Finalization | StoreFailure:
        if advice is None and not isinstance(code, ErrorCode):
            raise ValueError("Approved error code required")
        if self._tracing != (job.measurements is not None) or self._details != (
            job.measurements is not None and job.measurements.details is not None
        ):
            raise ValueError("Attempt tracking mode mismatch")
        c = self._alerts.c
        owner = (
            c.id == job.alert_id,
            c.enrichment_status == "PROCESSING",
            c.lease_token == job.lease_token,
        )
        state = "COMPLETED" if advice is not None else "FAILED"
        retry_at = None
        if delay is not None:
            remaining = c.enrichment_attempts < self._max_attempts
            state = case((remaining, "RETRY_PENDING"), else_="FAILED")
            retry_at = case((remaining, _now() + delay))

        outcome = Finalization.OWNERSHIP_LOST
        try:
            async with self._transaction() as session:
                # An UPDATE can evaluate its WHERE before waiting for a lock.
                # Even a lock-only blocker can outlast the lease without changing
                # the tuple. Acquire first, then check wall time in a new statement.
                locked = await session.scalar(
                    select(c.id).where(*owner).with_for_update()
                )
                if locked is not None:
                    result = await session.scalar(
                        update(self._alerts)
                        .where(*owner, c.lease_expires_at > _now())
                        .values(
                            enrichment_status=state,
                            lease_token=None,
                            lease_expires_at=None,
                            next_retry_at=retry_at,
                            last_error_code=code.value if code else None,
                            ai_advice=advice,
                            enriched_at=_now() if advice is not None else None,
                        )
                        .returning(c.enrichment_status)
                    )
                    if result is not None:
                        outcome = Finalization(result)
                        if self._tracing:
                            await tracking.finish(
                                session, self._alerts, job, code.value if code else None
                            )
        except _DB_ERRORS:
            return StoreFailure.DB_FAILURE
        return outcome
