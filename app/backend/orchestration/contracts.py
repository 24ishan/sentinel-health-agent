"""Immutable turn inputs and outputs. Adapters own their resource lifetimes."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID
from typing import Awaitable, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class OutputMode(StrEnum):
    FREE_TEXT = "free_text"
    EXTRACTIVE = "extractive"


class Tool(StrEnum):
    PROFILE = "get_patient_profile"
    HISTORY = "get_medical_history"
    ALERTS = "get_recent_alerts"


class Scope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    organization: str = Field(min_length=1, max_length=128, pattern=r"\S")
    principal: str = Field(min_length=1, max_length=128, pattern=r"\S")
    patient: str = Field(min_length=1, max_length=128, pattern=r"\S")
    permissions: frozenset[Tool]


class Limits(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, allow_inf_nan=False
    )
    models: StrictInt = Field(3, gt=0)
    tools: StrictInt = Field(4, gt=0)
    steps: StrictInt = Field(12, gt=0)
    overall_seconds: float = Field(60.0, gt=0)
    model_seconds: float = Field(25.0, gt=0)
    tool_seconds: float = Field(10.0, gt=0)


class Status(StrEnum):
    SUCCESS = "success"
    BUSY = "busy"
    OWNERSHIP_LOST = "ownership_lost"
    PUBLICATION_UNKNOWN = "publication_unknown"
    CLARIFICATION_REQUIRED = "clarification_required"
    UNSUPPORTED = "unsupported"
    DENIED = "denied"
    BUDGET_EXHAUSTED = "budget_exhausted"
    INVALID_MODEL_OUTPUT = "invalid_model_output"
    DEPENDENCY_FAILURE = "dependency_failure"


def valid_handle(value: object) -> bool:
    """Only canonical lowercase, hyphenated UUIDv4 strings."""
    if type(value) is not str or len(value) != 36:
        return False
    try:
        parsed = UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


@dataclass(frozen=True)
class Turn:
    message: str
    conversation: str | None = None


@dataclass(frozen=True)
class Observation:
    call_id: str
    tool: Tool
    result: str


@dataclass(frozen=True)
class Prompt:
    message: str
    history: tuple[str, ...]
    allowed: frozenset[Tool]
    observations: tuple[Observation, ...]


@dataclass(frozen=True)
class Invocation:
    tool: Tool
    scope: Scope
    limit: int | None = None

    @property
    def patient(self) -> str:
        return self.scope.patient


# Model returns untrusted {"text": str, "calls": list[dict]}.
Model = Callable[[Prompt], Awaitable[object]]
Executor = Callable[[Invocation], Awaitable[str]]
HistoryReader = Callable[[Scope, str], Awaitable[tuple[str, ...] | None]]


@dataclass(frozen=True)
class Record:
    tool: Tool | None
    status: Literal["rejected", "attempted", "completed", "failed"]


@dataclass(frozen=True)
class Outcome:
    status: Status
    models: int
    steps: int
    requests: int
    ledger: tuple[Record, ...]
    text: str | None = None

    @property
    def rejected(self) -> int:
        return self.requests - self.attempts

    @property
    def attempts(self) -> int:
        return sum(r.status != "rejected" for r in self.ledger)

    @property
    def tools_used(self) -> tuple[Tool, ...]:
        return tuple(r.tool for r in self.ledger if r.status == "completed" and r.tool)
