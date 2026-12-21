"""Single-event-loop synthetic advice gate. No database or worker integration."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, auto
from math import isfinite
from uuid import UUID, uuid4

from pydantic import ValidationError

from app.backend.authorization.contracts import EstablishedIdentity, Selection
from app.backend.orchestration.policy import valid_result_text

from .alert_enrichment import GeneratedAdvice


class ReviewUnavailable(Exception):
    """Generic failure without candidate, identity or dependency details."""


class State(Enum):
    PENDING = auto()
    RELEASED = auto()
    REJECTED = auto()
    CANCELLED = auto()
    EXPIRED = auto()
    SUPERSEDED = auto()


class Operation(Enum):
    INSPECT = auto()
    APPROVE = auto()
    REJECT = auto()
    READ = auto()


@dataclass(frozen=True, slots=True, repr=False)
class Target:
    alert_id: int
    event_id: UUID
    organization: str
    patient: str

    def __post_init__(self):
        if type(self.alert_id) is not int or type(self.event_id) is not UUID:
            raise ReviewUnavailable
        if type(self.organization) is not str or type(self.patient) is not str:
            raise ReviewUnavailable
        try:
            Selection(organization=self.organization, patient=self.patient)
        except ValidationError:
            raise ReviewUnavailable from None


@dataclass(frozen=True, slots=True, repr=False)
class CandidateRef:
    target: Target
    candidate_id: UUID
    version: int

    def __post_init__(self):
        if (
            type(self.target) is not Target
            or type(self.candidate_id) is not UUID
            or type(self.version) is not int
            or self.version < 1
        ):
            raise ReviewUnavailable


@dataclass(frozen=True, slots=True, repr=False)
class _Content:
    advice: str
    deadline: float


Authorize = Callable[[EstablishedIdentity, Operation, CandidateRef], Awaitable[bool]]


def _check_cancelled():
    if asyncio.current_task().cancelling():
        raise asyncio.CancelledError


def _instant(value: float) -> float:
    if type(value) is not int and (type(value) is not float or not isfinite(value)):
        raise ReviewUnavailable
    return value


class AdviceReview:
    """One trusted host owns submission, cancellation, state and policy wiring."""

    def __init__(self, authorize: Authorize, clock: Callable[[], float]):
        self._authorize = authorize
        self._clock = clock
        self._lock = asyncio.Lock()
        self._current: dict[int, CandidateRef] = {}
        self._events: dict[UUID, int] = {}
        self._states: dict[CandidateRef, State] = {}
        self._content: dict[CandidateRef, _Content] = {}

    def _now(self) -> float:
        try:
            return _instant(self._clock())
        except Exception:
            raise ReviewUnavailable from None

    def _finish(self, ref: CandidateRef, state: State):
        self._states[ref] = state
        if state is not State.RELEASED:
            del self._content[ref]

    def _state(self, ref: CandidateRef, now: float | None = None) -> State:
        if type(ref) is not CandidateRef or ref not in self._states:
            raise ReviewUnavailable
        if self._states[ref] is State.PENDING:
            if now is None:
                now = self._now()
            if now >= self._content[ref].deadline:
                self._finish(ref, State.EXPIRED)
        return self._states[ref]

    async def submit(
        self,
        target: Target,
        generated: GeneratedAdvice,
        deadline: float,
        *,
        replaces: CandidateRef | None = None,
    ) -> CandidateRef:
        if (
            type(target) is not Target
            or type(generated) is not GeneratedAdvice
            or type(generated.advice) is not str
            or not valid_result_text(generated.advice)
            or (replaces is not None and type(replaces) is not CandidateRef)
        ):
            raise ReviewUnavailable
        async with self._lock:
            _check_cancelled()
            now = self._now()
            old = self._current.get(target.alert_id)
            if (
                _instant(deadline) <= now
                or old != replaces
                or (old is not None and old.target != target)
                or self._events.get(target.event_id, target.alert_id) != target.alert_id
            ):
                raise ReviewUnavailable
            ref = CandidateRef(target, uuid4(), old.version + 1 if old else 1)
            if old is not None:
                if self._state(old, now) is State.PENDING:
                    self._finish(old, State.SUPERSEDED)
                # A prior release remains historical, never a fallback.
                self._content.pop(old, None)
            self._events[target.event_id] = target.alert_id
            self._current[target.alert_id] = ref
            self._content[ref] = _Content(generated.advice, deadline)
            self._states[ref] = State.PENDING
            return ref

    async def state(self, ref: CandidateRef) -> State:
        async with self._lock:
            _check_cancelled()
            return self._state(ref)

    def _require(self, ref: CandidateRef, state: State):
        _check_cancelled()
        if (
            type(ref) is not CandidateRef
            or self._current.get(ref.target.alert_id) != ref
            or self._state(ref) is not state
        ):
            raise ReviewUnavailable

    async def cancel(self, ref: CandidateRef) -> None:
        async with self._lock:
            self._require(ref, State.PENDING)
            self._finish(ref, State.CANCELLED)

    async def _check(
        self, identity: EstablishedIdentity, operation: Operation, ref: CandidateRef
    ) -> None:
        expected = State.RELEASED if operation is Operation.READ else State.PENDING
        async with self._lock:
            self._require(ref, expected)
        if type(identity) is not EstablishedIdentity:
            raise ReviewUnavailable
        try:
            subject = EstablishedIdentity.model_validate(identity)
            allowed = await self._authorize(subject, operation, ref)
        except Exception:
            allowed = False
        _check_cancelled()
        if allowed is not True:
            raise ReviewUnavailable

    async def inspect(self, identity: EstablishedIdentity, ref: CandidateRef) -> str:
        await self._check(identity, Operation.INSPECT, ref)
        async with self._lock:
            self._require(ref, State.PENDING)
            return self._content[ref].advice

    async def decide(
        self, identity: EstablishedIdentity, ref: CandidateRef, decision: Operation
    ) -> State:
        if decision is Operation.APPROVE:
            result = State.RELEASED
        elif decision is Operation.REJECT:
            result = State.REJECTED
        else:
            raise ReviewUnavailable
        await self._check(identity, decision, ref)
        async with self._lock:
            self._require(ref, State.PENDING)
            self._finish(ref, result)
            return result

    async def read(self, identity: EstablishedIdentity, ref: CandidateRef) -> str:
        await self._check(identity, Operation.READ, ref)
        async with self._lock:
            self._require(ref, State.RELEASED)
            return self._content[ref].advice
