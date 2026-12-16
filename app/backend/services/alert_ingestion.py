"""Validate simulator readings offline and persist abnormal events atomically."""

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Literal
from uuid import UUID

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# Synthetic simulator rules only, not clinical thresholds. 100 is undefined.
_HEART_RATE_RANGES = {
    "NORMAL": (60, 99),
    "WARNING": (101, 120),
    "CRITICAL": (121, 160),
}


class InvalidEventError(ValueError):
    """A reading violates the simulator event contract."""


@dataclass(frozen=True)
class AlertEvent:
    event_id: UUID
    patient_id: str
    heart_rate: int
    event_timestamp: datetime
    status: Literal["WARNING", "CRITICAL"]


def validate_event(data: object) -> AlertEvent | None:
    """Return a normalized alert, or None for a fully validated NORMAL reading.

    Raise InvalidEventError on invalid input. Ignore extra fields including SpO2.
    Patient existence is checked separately during persistence.
    """
    if not isinstance(data, dict):
        raise InvalidEventError("event must be a JSON object")

    raw_id = data.get("event_id")
    if not isinstance(raw_id, str):
        raise InvalidEventError("event_id must be a UUID string")
    try:
        event_id = UUID(raw_id)
    except ValueError as exc:
        raise InvalidEventError("event_id must be a valid UUID") from exc

    patient_id = data.get("patient_id")
    if not isinstance(patient_id, str) or not patient_id.strip():
        raise InvalidEventError("patient_id must be a non-empty string")

    raw_time = data.get("timestamp")
    if not isinstance(raw_time, str):
        raise InvalidEventError("timestamp must be an ISO 8601 string")
    try:
        timestamp = datetime.fromisoformat(raw_time)
        if timestamp.tzinfo is None:
            raise ValueError("missing UTC offset")
        event_timestamp = timestamp.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise InvalidEventError("timestamp must be timezone-aware ISO 8601") from exc

    heart_rate = data.get("heart_rate")
    if type(heart_rate) is not int or heart_rate <= 0:
        raise InvalidEventError("heart_rate must be a positive integer")

    status = data.get("status")
    if not isinstance(status, str) or status not in _HEART_RATE_RANGES:
        raise InvalidEventError("status must be NORMAL, WARNING or CRITICAL")
    low, high = _HEART_RATE_RANGES[status]
    if not low <= heart_rate <= high:
        raise InvalidEventError(f"heart_rate must be {low}–{high} for status {status}")

    if status == "NORMAL":
        return None
    return AlertEvent(event_id, patient_id, heart_rate, event_timestamp, status)


class IngestionOutcome(Enum):
    INSERTED = "INSERTED"
    DUPLICATE = "DUPLICATE"
    CONFLICT = "CONFLICT"
    INVALID_EVENT = "INVALID_EVENT"
    IGNORED_NORMAL = "IGNORED_NORMAL"
    DB_FAILURE = "DB_FAILURE"


async def ingest_event(
    data: object, session_factory: "async_sessionmaker[AsyncSession]"
) -> IngestionOutcome:
    """Use AsyncSessionLocal for one transaction per validated alert.

    DB_FAILURE includes ambiguous commits. Replay the original event with the
    same UUID. Cancellation propagates without reporting a successful write.
    """
    try:
        event = validate_event(data)
    except InvalidEventError:
        return IngestionOutcome.INVALID_EVENT
    if event is None:
        return IngestionOutcome.IGNORED_NORMAL

    from sqlalchemy.exc import SQLAlchemyError

    try:
        async with session_factory.begin() as session:
            outcome = await _persist_alert(session, event)
    except (SQLAlchemyError, OSError):
        return IngestionOutcome.DB_FAILURE
    return outcome


async def _persist_alert(
    session: "AsyncSession", event: AlertEvent
) -> IngestionOutcome:
    """Compute a provisional outcome inside the caller's transaction."""
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert

    from app.backend.models import ClinicalAlert, Patient

    # The migrated table lacks the fresh schema's FK. Protect the patient
    # against deletion or key changes until this transaction completes.
    patient = await session.scalar(
        select(Patient.id)
        .where(Patient.id == event.patient_id)
        .with_for_update(read=True, key_share=True)
    )
    alerts = ClinicalAlert.__table__
    if patient is not None:
        statement = (
            insert(alerts)
            .values(
                event_id=event.event_id,
                patient_id=event.patient_id,
                heart_rate=event.heart_rate,
                status=event.status,
                event_timestamp=event.event_timestamp,
                enrichment_status="PENDING",
                enrichment_attempts=0,
                ai_advice=None,
                lease_token=None,
                lease_expires_at=None,
                next_retry_at=None,
                last_error_code=None,
                enriched_at=None,
            )
            .on_conflict_do_nothing(index_elements=[alerts.c.event_id])
            .returning(alerts.c.id)
        )
        if await session.scalar(statement) is not None:
            return IngestionOutcome.INSERTED

    # A separate READ COMMITTED statement can see a concurrent winner.
    # A replay may also outlive its patient on the migrated schema.
    result = await session.execute(
        select(
            alerts.c.patient_id,
            alerts.c.heart_rate,
            alerts.c.status,
            alerts.c.event_timestamp,
        ).where(alerts.c.event_id == event.event_id)
    )
    existing = result.one_or_none()
    if existing is None:
        if patient is None:
            return IngestionOutcome.INVALID_EVENT
        # The insert lost a conflict but we cannot verify the winning row.
        return IngestionOutcome.DB_FAILURE

    # PostgreSQL timestamptz and the validated UTC timestamp compare by instant.
    if tuple(existing) == (
        event.patient_id,
        event.heart_rate,
        event.status,
        event.event_timestamp,
    ):
        return IngestionOutcome.DUPLICATE
    return IngestionOutcome.CONFLICT
