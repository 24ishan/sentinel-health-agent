"""Offline validation of decoded synthetic readings."""

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import UUID

import pytest


@pytest.fixture(scope="module")
def ingestion():
    with patch("dotenv.load_dotenv"):
        from app.backend.services import alert_ingestion

    return alert_ingestion


READING = {
    "event_id": "abcdefab-1234-4abc-8abc-0123456789ab",
    "patient_id": "synthetic-1",
    "heart_rate": 110,
    "timestamp": "2026-01-01T01:30:00.123456+05:30",
    "status": "WARNING",
}


@pytest.mark.parametrize(
    "status,rate",
    [
        ("WARNING", 101),
        ("WARNING", 120),
        ("CRITICAL", 121),
        ("CRITICAL", 160),
    ],
)
def test_alert_boundaries_and_utc(ingestion, status, rate):
    event = ingestion.validate_event(dict(READING, status=status, heart_rate=rate))
    assert event == ingestion.AlertEvent(
        event_id=UUID(READING["event_id"]),
        patient_id="synthetic-1",
        heart_rate=rate,
        event_timestamp=datetime(2025, 12, 31, 20, 0, 0, 123456, tzinfo=timezone.utc),
        status=status,
    )
    assert event.event_timestamp.tzinfo is timezone.utc


@pytest.mark.parametrize("rate", [60, 99])
def test_normal_is_ignored_only_after_validation(ingestion, rate):
    data = dict(READING, status="NORMAL", heart_rate=rate)
    assert ingestion.validate_event(data) is None
    del data["event_id"]
    with pytest.raises(ingestion.InvalidEventError, match="event_id"):
        ingestion.validate_event(data)


@pytest.mark.parametrize("field", READING.keys())
def test_missing_field(ingestion, field):
    data = READING.copy()
    del data[field]
    with pytest.raises(ingestion.InvalidEventError, match=field):
        ingestion.validate_event(data)


@pytest.mark.parametrize("data", [None, [], "invalid", 42])
def test_non_object(ingestion, data):
    with pytest.raises(ingestion.InvalidEventError, match="event"):
        ingestion.validate_event(data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("event_id", None),
        ("event_id", "bad-id"),
        ("event_id", 123),
        ("patient_id", None),
        ("patient_id", ""),
        ("patient_id", "  "),
        ("patient_id", 1),
        ("timestamp", None),
        ("timestamp", 123),
        ("timestamp", "invalid"),
        ("timestamp", "2026-01-01T12:00:00"),
        ("timestamp", "0001-01-01T00:00:00+01:00"),
        ("status", None),
        ("status", []),
        ("status", "warning"),
        ("status", "UNKNOWN"),
        ("heart_rate", None),
        ("heart_rate", True),
        ("heart_rate", False),
        ("heart_rate", 110.5),
        ("heart_rate", 110.0),
        ("heart_rate", "110"),
        ("heart_rate", 0),
        ("heart_rate", -1),
    ],
)
def test_malformed_field(ingestion, field, value):
    with pytest.raises(ingestion.InvalidEventError, match=field):
        ingestion.validate_event({**READING, field: value})


@pytest.mark.parametrize(
    "status,rate",
    [
        ("NORMAL", 59),
        ("NORMAL", 100),
        ("NORMAL", 101),
        ("WARNING", 99),
        ("WARNING", 100),
        ("WARNING", 121),
        ("CRITICAL", 100),
        ("CRITICAL", 120),
        ("CRITICAL", 161),
    ],
)
def test_undefined_or_mismatched_severity(ingestion, status, rate):
    with pytest.raises(ingestion.InvalidEventError, match="heart_rate"):
        ingestion.validate_event(dict(READING, status=status, heart_rate=rate))


@pytest.mark.parametrize("spo2", [None, 97, -1, {"invalid": True}])
def test_spo2_is_ignored(ingestion, spo2):
    data = dict(READING, timestamp="2025-12-31T20:00:00.123456Z", spo2=spo2)
    assert ingestion.validate_event(data) == ingestion.validate_event(READING)
