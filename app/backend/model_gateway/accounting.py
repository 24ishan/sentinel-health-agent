"""Validated, content-free snapshots. All elapsed times are in seconds."""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from .contracts import Model, Operation


def _require(valid: bool) -> None:
    if not valid:
        raise ValueError("Invalid gateway accounting metadata")


def _nonnegative(value: float | None) -> None:
    if value is not None:
        _require(type(value) in (int, float) and 0 <= value < float("inf"))


class Source(StrEnum):
    REPORTED = "reported"
    ESTIMATED = "estimated"
    UNKNOWN = "unavailable"
    NA = "not_applicable"


@dataclass(frozen=True, slots=True)
class Count:
    source: Source = Source.UNKNOWN
    value: int | None = None

    def __post_init__(self) -> None:
        _require(type(self.source) is Source)
        if self.source in (Source.REPORTED, Source.ESTIMATED):
            _require(type(self.value) is int and self.value >= 0)
        else:
            _require(self.value is None)


class CostKind(StrEnum):
    API_ESTIMATE = "estimated_api"
    API_BILLED = "reconciled_api"
    LOCAL_ESTIMATE = "estimated_local"
    UNKNOWN = "unavailable"
    NA = "not_applicable"


class Currency(StrEnum):
    USD = "USD"
    INR = "INR"


@dataclass(frozen=True, slots=True)
class Cost:
    kind: CostKind = CostKind.UNKNOWN
    amount: Decimal | None = None
    currency: Currency | None = None
    pricing_revision: int | None = None
    reconciled: bool = False

    def __post_init__(self) -> None:
        _require(type(self.kind) is CostKind and type(self.reconciled) is bool)
        _require(self.reconciled == (self.kind is CostKind.API_BILLED))
        if self.kind in (CostKind.UNKNOWN, CostKind.NA):
            _require(self.amount is None and self.currency is None)
        else:
            _require(type(self.currency) is Currency)
            _require(type(self.amount) is Decimal and self.amount.is_finite())
            _require(self.amount >= 0)
        if self.kind in (CostKind.API_ESTIMATE, CostKind.LOCAL_ESTIMATE):
            _require(type(self.pricing_revision) is int and self.pricing_revision > 0)
        else:
            _require(self.pricing_revision is None)


class Outcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    OVERLOADED = "overloaded"


@dataclass(frozen=True, slots=True, kw_only=True)
class Attempt:
    ordinal: int
    outcome: Outcome
    dispatched: bool | None
    elapsed_seconds: float
    effective: Model | None = None
    input_tokens: Count = Count()
    output_tokens: Count = Count()
    provider_seconds: float | None = None
    local_energy_joules: float | None = None
    cost: Cost = Cost()
    fallback: bool = False

    def __post_init__(self) -> None:
        _require(type(self.ordinal) is int and self.ordinal > 0)
        _require(type(self.outcome) is Outcome)
        _require(self.outcome not in (Outcome.REJECTED, Outcome.OVERLOADED))
        _require(
            type(self.fallback) is bool and (not self.fallback or self.ordinal > 1)
        )
        _require(self.dispatched is None or type(self.dispatched) is bool)
        _require(self.outcome is not Outcome.SUCCESS or self.dispatched is True)
        if self.effective is not None:
            _require(
                type(self.effective) is Model and self.effective is not Model.DEFAULT
            )
        _require(type(self.input_tokens) is Count and type(self.output_tokens) is Count)
        _require(type(self.cost) is Cost)
        _require(self.elapsed_seconds is not None)
        _nonnegative(self.elapsed_seconds)
        _nonnegative(self.provider_seconds)
        _nonnegative(self.local_energy_joules)
        if self.dispatched is False:
            _require(self.cost.kind in (CostKind.NA, CostKind.UNKNOWN))
        if (
            self.cost.reconciled
            or self.provider_seconds is not None
            or self.local_energy_joules is not None
            or self.input_tokens.source is Source.REPORTED
            or self.output_tokens.source is Source.REPORTED
        ):
            _require(self.dispatched is True)


@dataclass(frozen=True, slots=True, kw_only=True)
class Request:
    """One final snapshot. Attempts inherit correlation and requested profile."""

    request_id: UUID
    operation: Operation
    requested: Model
    outcome: Outcome
    elapsed_seconds: float
    queue_seconds: float | None = None
    embedding_items: int | None = None
    attempts: tuple[Attempt, ...] = ()

    def __post_init__(self) -> None:
        _require(type(self.request_id) is UUID and self.request_id.version == 4)
        _require(type(self.operation) is Operation and type(self.outcome) is Outcome)
        _require(
            type(self.requested) is Model and self.requested.operation is self.operation
        )
        _require(self.elapsed_seconds is not None)
        _nonnegative(self.elapsed_seconds)
        _nonnegative(self.queue_seconds)
        _require(
            self.queue_seconds is None or self.queue_seconds <= self.elapsed_seconds
        )
        if self.embedding_items is not None:
            _require(self.operation is Operation.EMBED)
            _require(type(self.embedding_items) is int and self.embedding_items > 0)
        _require(type(self.attempts) is tuple)
        if self.outcome in (Outcome.REJECTED, Outcome.OVERLOADED):
            _require(not self.attempts)
        for index, attempt in enumerate(self.attempts, 1):
            _require(type(attempt) is Attempt and attempt.ordinal == index)
            _require(attempt.elapsed_seconds <= self.elapsed_seconds)
            if attempt.effective is not None:
                _require(attempt.effective.operation is self.operation)
            if self.operation is Operation.EMBED:
                _require(attempt.output_tokens.source in (Source.NA, Source.UNKNOWN))
            if index < len(self.attempts):
                _require(not attempt.fallback)
                _require(attempt.outcome in (Outcome.FAILURE, Outcome.TIMEOUT))
        if self.outcome is Outcome.SUCCESS:
            _require(
                bool(self.attempts) and self.attempts[-1].outcome is Outcome.SUCCESS
            )
        if self.attempts and self.attempts[-1].outcome is Outcome.CANCELLED:
            _require(self.outcome in (Outcome.CANCELLED, Outcome.TIMEOUT))
