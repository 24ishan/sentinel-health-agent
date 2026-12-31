"""Content-free contract for the local operator snapshot."""

from datetime import datetime
from hashlib import sha256
from typing import Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    model_validator,
)

STATES = ("pending", "processing", "retry_pending", "failed", "completed", "legacy")
ORIGIN = "http://127.0.0.1:8000"
PATH = "/operations/overview"
ALERTS = "/operations/alerts"
PAGE_SIZE = 10
TIMELINE_LIMIT = 10


def operator_key(phrase: str) -> str:
    """Encode a high-entropy temporary phrase as a header-safe capability."""
    if not (
        24 <= len(phrase) <= 128
        and phrase.isascii()
        and phrase.isprintable()
        and phrase == phrase.strip()
    ):
        raise ValueError("Use 24–128 printable ASCII characters without outer spaces.")
    return sha256(phrase.encode("ascii")).hexdigest()


class Overview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    observed_at: AwareDatetime
    pending: NonNegativeInt
    processing: NonNegativeInt
    retry_pending: NonNegativeInt
    failed: NonNegativeInt
    completed: NonNegativeInt
    legacy: NonNegativeInt
    attempts: NonNegativeInt
    rejections: NonNegativeInt

    @property
    def alerts(self) -> int:
        return sum(getattr(self, state) for state in STATES)


ErrorCategory = Literal[
    "TIMEOUT",
    "CONTEXT_UNAVAILABLE",
    "RETRIEVAL_FAILED",
    "INFERENCE_FAILED",
    "INVALID_ADVICE",
    "ATTEMPTS_EXHAUSTED",
    "OTHER",
]


class RetrievalHit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    rank: int = Field(ge=1, le=2)
    chunk_ref: str | None = Field(pattern=r"^[0-9a-f]{32}$")
    cosine_distance: float | None = Field(ge=0, le=2, allow_inf_nan=False)


class AttemptDetails(BaseModel):
    """Only approved final Ollama response fields. Durations are nanoseconds."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    hits: list[RetrievalHit] = Field(max_length=2)
    model: Literal["llama3.2", "llama3.2:latest"] | None = None
    total_duration: NonNegativeInt | None = None
    load_duration: NonNegativeInt | None = None
    prompt_eval_duration: NonNegativeInt | None = None
    eval_duration: NonNegativeInt | None = None
    prompt_eval_count: NonNegativeInt | None = None
    eval_count: NonNegativeInt | None = None


class Attempt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    attempt: int = Field(gt=0)
    claimed_at: AwareDatetime
    finished_at: AwareDatetime | None
    outcome: Literal[
        "INCOMPLETE", "INTERRUPTED", "COMPLETED", "RETRY_PENDING", "FAILED"
    ]
    context_outcome: Literal["OK", "FAILED", "TIMEOUT"] | None
    retrieval_outcome: Literal["OK", "EMPTY", "FAILED", "TIMEOUT"] | None
    retrieval_ns: NonNegativeInt | None
    documents: NonNegativeInt | None
    generation_outcome: Literal["OK", "INVALID", "FAILED", "TIMEOUT"] | None
    generation_ns: NonNegativeInt | None
    error: ErrorCategory | None
    retry_at: AwareDatetime | None
    details: AttemptDetails | None = None

    @model_validator(mode="after")
    def consistent(self):
        unfinished = self.outcome in ("INCOMPLETE", "INTERRUPTED")
        if self.details is not None:
            hits = self.details.hits
            provider = self.details.model_dump(exclude={"hits"}, exclude_none=True)
            if (
                unfinished
                or len(hits) != (self.documents or 0)
                or any(hit.rank != i for i, hit in enumerate(hits, 1))
                or (provider and self.generation_outcome not in ("OK", "INVALID"))
            ):
                raise ValueError("Inconsistent attempt details")
        failure = self.outcome in ("FAILED", "RETRY_PENDING")
        if (
            unfinished != (self.finished_at is None)
            or (unfinished and self.context_outcome is not None)
            or failure != (self.error is not None)
            or (self.outcome == "RETRY_PENDING") != (self.retry_at is not None)
            or (self.retrieval_outcome is None) != (self.retrieval_ns is None)
            or (self.generation_outcome is None) != (self.generation_ns is None)
            or (self.retrieval_outcome and self.context_outcome != "OK")
            or (self.generation_outcome and self.retrieval_outcome != "OK")
            or (self.retrieval_outcome in ("OK", "EMPTY"))
            != (self.documents is not None)
            or (self.retrieval_outcome == "OK" and not self.documents)
            or (self.outcome == "COMPLETED" and self.generation_outcome != "OK")
        ):
            raise ValueError("Inconsistent attempt")
        return self


class Execution(BaseModel):
    """Current workflow metadata only. A claim may end before any inference."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    reference: str = Field(pattern=r"^[0-9a-f]{16}$")
    state: Literal["PENDING", "PROCESSING", "RETRY_PENDING", "FAILED", "COMPLETED"]
    event_at: AwareDatetime
    recorded_at: datetime | None
    attempts: NonNegativeInt
    next_retry_at: AwareDatetime | None
    lease_expires_at: AwareDatetime | None
    enriched_at: AwareDatetime | None
    error: ErrorCategory | None

    timeline: list[Attempt] | None = Field(default=None, max_length=TIMELINE_LIMIT)

    @model_validator(mode="after")
    def check_dates(self):
        previous = 0
        for record in self.timeline or ():
            if not previous < record.attempt <= self.attempts:
                raise ValueError("Inconsistent attempt order")
            previous = record.attempt
        for state, date in (
            ("RETRY_PENDING", self.next_retry_at),
            ("PROCESSING", self.lease_expires_at),
            ("COMPLETED", self.enriched_at),
        ):
            if (self.state == state) != (date is not None):
                raise ValueError("Inconsistent workflow timestamp")
        return self


class ExecutionPage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    observed_at: AwareDatetime
    items: list[Execution] = Field(max_length=PAGE_SIZE)
    has_more: bool
    detail_reads: bool = False
    scripted: bool = False
    verified_ollama: bool = False
