"""Validate decoded simulator readings without consulting external services."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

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
