"""Sequential, in-memory observations of synthetic evaluation stages only."""

from asyncio import CancelledError
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum, auto
from math import isclose
from time import monotonic_ns
from uuid import UUID, uuid4

from app.backend.model_gateway.accounting import Count, Outcome, Request
from app.backend.model_gateway.contracts import Operation
from app.backend.orchestration.audit import TurnAudit
from tests.evaluation_contract import CASES, Mode, baseline

_CASE_IDS = frozenset(case.id for case in CASES)


class Stage(Enum):
    RETRIEVE = auto()
    GENERATE = auto()
    SCORE = auto()


class Exit(Enum):
    RETURNED = auto()
    FAILED = auto()
    TIMEOUT = auto()
    CANCELLED = auto()


class Verdict(Enum):
    CORRECT = auto()
    INCORRECT = auto()


@dataclass(frozen=True, slots=True)
class Span:
    run_id: UUID
    case_id: str
    stage: Stage
    stage_id: UUID


@dataclass(frozen=True, slots=True)
class AttemptSummary:
    outcome: Outcome
    dispatched: bool | None
    fallback: bool
    elapsed_seconds: float
    provider_seconds: float | None
    input_tokens: Count
    output_tokens: Count


@dataclass(frozen=True, slots=True)
class RequestSummary:
    request_id: UUID
    operation: Operation
    outcome: Outcome
    elapsed_seconds: float
    queue_seconds: float | None
    attempts: tuple[AttemptSummary, ...]


def _summarize(request: Request) -> RequestSummary:
    # Gateway policy permits three primary attempts and one final fallback.
    attempts = request.attempts
    if len(attempts) > 4 or (len(attempts) == 4 and not attempts[-1].fallback):
        raise ValueError("Invalid gateway attempt budget")
    # Only queue and sequential local attempts are disjoint. Check containment
    # without reporting their sum or adding provider time to local time.
    used = (request.queue_seconds or 0) + sum(a.elapsed_seconds for a in attempts)
    if used > request.elapsed_seconds and not isclose(used, request.elapsed_seconds):
        raise ValueError("Invalid gateway intervals")
    return RequestSummary(
        request.request_id,
        request.operation,
        request.outcome,
        request.elapsed_seconds,
        request.queue_seconds,
        tuple(
            AttemptSummary(
                a.outcome,
                a.dispatched,
                a.fallback,
                a.elapsed_seconds,
                a.provider_seconds,
                a.input_tokens,
                a.output_tokens,
            )
            for a in attempts
        ),
    )


@dataclass(frozen=True, slots=True)
class Record:
    span: Span
    exit: Exit
    elapsed_ns: int
    turn: TurnAudit | None
    request: RequestSummary | None
    verdict: Verdict | None
    empty_retrieval: bool


class Trace:
    """One trusted host, one active span. Closing permits a partial run."""

    __slots__ = (
        "_baseline",
        "_primary",
        "_run_id",
        "_ids",
        "_records",
        "_active",
        "_closed",
        "_turn",
        "_request",
        "_verdict",
        "_empty",
    )

    def __init__(self, mode: Mode):
        self._baseline = baseline(mode)
        self._primary = Stage.GENERATE if mode is Mode.FIXED else Stage.RETRIEVE
        self._run_id = uuid4()
        self._ids = {self._run_id}
        self._records: dict[tuple[str, Stage], Record] = {}
        self._active: Span | None = None
        self._turn: TurnAudit | None = None
        self._request: RequestSummary | None = None
        self._verdict: Verdict | None = None
        self._closed = False
        self._empty = False

    @property
    def baseline(self):
        return self._baseline

    @property
    def run_id(self):
        return self._run_id

    @property
    def records(self) -> tuple[Record, ...]:
        return tuple(self._records.values())

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self):
        if self._closed or self._active is not None:
            raise ValueError("Cannot close trace")
        self._closed = True

    def _claim(self, identity):
        if identity in self._ids:
            raise ValueError("Duplicate trace identity")
        self._ids.add(identity)

    def _next(self, case_id):
        stage = self._primary
        while True:
            previous = self._records.get((case_id, stage))
            if previous is None:
                return stage
            if (
                stage is Stage.SCORE
                or previous.exit is not Exit.RETURNED
                or (
                    previous.request is not None
                    and previous.request.outcome is not Outcome.SUCCESS
                )
            ):
                return None
            if (
                self.baseline.mode is Mode.COMPOSED
                and stage is Stage.RETRIEVE
                and not previous.empty_retrieval
            ):
                stage = Stage.GENERATE
            else:
                stage = Stage.SCORE

    @contextmanager
    def stage(self, case_id: str, stage: Stage):
        if (
            self._closed
            or self._active is not None
            or type(case_id) is not str
            or case_id not in _CASE_IDS
            or type(stage) is not Stage
            or stage is not self._next(case_id)
        ):
            raise ValueError("Invalid evaluation stage")

        span = Span(self._run_id, case_id, stage, uuid4())
        self._claim(span.stage_id)
        self._empty = False
        self._active = span
        start = monotonic_ns()
        terminal = Exit.FAILED
        try:
            yield span
            terminal = Exit.RETURNED
        except CancelledError:
            terminal = Exit.CANCELLED
            raise
        except TimeoutError:
            terminal = Exit.TIMEOUT
            raise
        finally:
            self._records[case_id, stage] = Record(
                span,
                terminal,
                monotonic_ns() - start,
                self._turn,
                self._request,
                self._verdict if terminal is Exit.RETURNED else None,
                self._empty and terminal is Exit.RETURNED,
            )
            self._turn = self._request = self._verdict = None
            self._active = None

    def empty_retrieval(self, span: Span):
        """Explicitly account for RegistryAnswer skipping the generator."""
        self._check(span)
        if (
            self.baseline.mode is not Mode.COMPOSED
            or span.stage is not Stage.RETRIEVE
            or self._empty
        ):
            raise ValueError("Invalid empty retrieval")
        self._empty = True

    def _check(self, span, *, scoring=False):
        if (
            span is None
            or span is not self._active
            or (span.stage is Stage.SCORE) != scoring
        ):
            raise ValueError("Expected the active stage handle")

    def turn(self, span: Span, audit: TurnAudit):
        """Attach only a real, returned turn projection supplied by the host."""
        self._check(span)
        if type(audit) is not TurnAudit or self._turn is not None:
            raise ValueError("Invalid turn observation")
        self._claim(audit.operation_id)
        self._turn = audit

    def gateway(self, span: Span, request: Request):
        self._check(span)
        operation = (
            Operation.EMBED if span.stage is Stage.RETRIEVE else Operation.GENERATE
        )
        if (
            type(request) is not Request
            or request.operation is not operation
            or self._request is not None
        ):
            raise ValueError("Invalid gateway observation")
        summary = _summarize(request)
        self._claim(request.request_id)
        self._request = summary

    def verdict(self, span: Span, value: Verdict):
        """Only an explicit answer judgment. Retrieval has no threshold."""
        self._check(span, scoring=True)
        if (
            self.baseline.mode is Mode.RETRIEVAL
            or type(value) is not Verdict
            or self._verdict is not None
        ):
            raise ValueError("Invalid evaluation verdict")
        self._verdict = value
