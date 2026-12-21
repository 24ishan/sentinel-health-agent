"""Content-free projection of one returned turn outcome. No storage or delivery."""

from dataclasses import dataclass
from uuid import UUID

from .contracts import Outcome, Record, Status

_INVALID = "Invalid turn audit metadata"


@dataclass(frozen=True, slots=True)
class TurnAudit:
    operation_id: UUID
    status: Status
    models: int
    steps: int
    requests: int
    attempts: int
    rejected: int
    completed: int
    failed: int

    def __post_init__(self) -> None:
        counts = (
            self.models,
            self.steps,
            self.requests,
            self.attempts,
            self.rejected,
            self.completed,
            self.failed,
        )
        if (
            type(self.operation_id) is not UUID
            or self.operation_id.version != 4
            or type(self.status) is not Status
            or any(type(n) is not int or n < 0 for n in counts)
            or self.models > self.steps
            or self.requests != self.attempts + self.rejected
            or self.attempts != self.completed + self.failed
        ):
            raise ValueError(_INVALID)


def project_turn(operation_id: UUID, outcome: Outcome) -> TurnAudit:
    """Use a fresh host UUID and the final coordinator outcome for durable turns."""
    if (
        type(outcome) is not Outcome
        or type(outcome.requests) is not int
        or type(outcome.ledger) is not tuple
        or len(outcome.ledger) > outcome.requests
    ):
        raise ValueError(_INVALID)

    completed = failed = 0
    for record in outcome.ledger:
        if (
            type(record) is not Record
            or type(record.status) is not str
            or record.status not in ("rejected", "completed", "failed")
        ):
            raise ValueError(_INVALID)
        completed += record.status == "completed"
        failed += record.status == "failed"

    # Oversized batches contribute requests without allocating ledger entries.
    return TurnAudit(
        operation_id=operation_id,
        status=outcome.status,
        models=outcome.models,
        steps=outcome.steps,
        requests=outcome.requests,
        attempts=outcome.attempts,
        rejected=outcome.rejected,
        completed=completed,
        failed=failed,
    )
