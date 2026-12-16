"""Offline validation and transaction orchestration for synthetic readings."""

import asyncio
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession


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


@pytest.fixture
def factory(ingestion):
    tables = SimpleNamespace(
        POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        POSTGRES_MEDICAL_HISTORY_TABLE="medical_history",
        POSTGRES_PATIENTS_TABLE="patients",
    )
    factory = MagicMock()
    session = MagicMock(spec=AsyncSession)
    factory.begin.return_value.__aenter__.return_value = session
    session.scalar = AsyncMock(side_effect=[READING["patient_id"], 42])
    session.execute = AsyncMock(return_value=MagicMock())
    with patch.dict(sys.modules, {"app.utils.config": tables}):
        yield factory


@pytest.mark.parametrize(
    "data,expected",
    [
        ({}, "INVALID_EVENT"),
        (dict(READING, status="NORMAL", heart_rate=80), "IGNORED_NORMAL"),
    ],
)
def test_no_transaction_for_non_alerts(ingestion, data, expected):
    factory = MagicMock()
    assert (
        asyncio.run(ingestion.ingest_event(data, factory))
        is ingestion.IngestionOutcome[expected]
    )
    factory.begin.assert_not_called()


def test_pending_insert(ingestion, factory):
    outcome = asyncio.run(ingestion.ingest_event(dict(READING, spo2=object()), factory))
    assert outcome is ingestion.IngestionOutcome.INSERTED
    factory.begin.assert_called_once_with()
    transaction = factory.begin.return_value
    transaction.__aexit__.assert_awaited_once_with(None, None, None)
    session = transaction.__aenter__.return_value
    patient, write = session.scalar.await_args_list
    dialect = postgresql.dialect()
    lookup = patient.args[0].compile(dialect=dialect)
    assert "FOR KEY SHARE" in str(lookup)
    assert list(lookup.params.values()) == [READING["patient_id"]]
    compiled = write.args[0].compile(dialect=dialect)
    assert "ON CONFLICT (event_id) DO NOTHING RETURNING clinical_alerts.id" in str(
        compiled
    )
    params = compiled.params
    assert params["event_id"] == UUID(READING["event_id"])
    assert params["event_timestamp"] == datetime(
        2025, 12, 31, 20, 0, 0, 123456, tzinfo=timezone.utc
    )
    for field in ("patient_id", "heart_rate", "status"):
        assert params[field] == READING[field]
    assert params["enrichment_status"] == "PENDING"
    assert params["enrichment_attempts"] == 0
    for field in (
        "ai_advice",
        "lease_token",
        "lease_expires_at",
        "next_retry_at",
        "last_error_code",
        "enriched_at",
    ):
        assert params[field] is None
    session.execute.assert_not_awaited()


STORED = ("synthetic-1", 110, "WARNING", datetime.fromisoformat(READING["timestamp"]))


@pytest.mark.parametrize(
    "existing,expected",
    [
        (STORED, "DUPLICATE"),
        (("other", *STORED[1:]), "CONFLICT"),
        ((STORED[0], 111, *STORED[2:]), "CONFLICT"),
        ((*STORED[:2], "CRITICAL", STORED[3]), "CONFLICT"),
        ((*STORED[:3], STORED[3].replace(year=2024)), "CONFLICT"),
        (None, "DB_FAILURE"),
    ],
)
def test_insert_conflict_is_read_only(ingestion, factory, existing, expected):
    session = factory.begin.return_value.__aenter__.return_value
    session.scalar.side_effect = [READING["patient_id"], None]
    session.execute.return_value.one_or_none.return_value = existing
    outcome = asyncio.run(ingestion.ingest_event(READING, factory))
    assert outcome is ingestion.IngestionOutcome[expected]
    session.execute.assert_awaited_once()
    lookup = session.execute.await_args.args[0]
    assert lookup.is_select
    assert list(lookup.compile().params.values()) == [UUID(READING["event_id"])]
    assert "enrichment_status" not in str(lookup)


@pytest.mark.parametrize(
    "existing,expected",
    [
        (None, "INVALID_EVENT"),
        (STORED, "DUPLICATE"),
        (("other", *STORED[1:]), "CONFLICT"),
    ],
)
def test_missing_patient_never_inserts(ingestion, factory, existing, expected):
    session = factory.begin.return_value.__aenter__.return_value
    session.scalar.side_effect = [None]
    session.execute.return_value.one_or_none.return_value = existing
    assert (
        asyncio.run(ingestion.ingest_event(READING, factory))
        is ingestion.IngestionOutcome[expected]
    )
    session.scalar.assert_awaited_once()
    assert session.execute.await_args.args[0].is_select


@pytest.mark.parametrize("stage", ["begin", "patient", "insert", "lookup", "commit"])
def test_transaction_failure(ingestion, factory, stage):
    transaction = factory.begin.return_value
    session = transaction.__aenter__.return_value
    error = SQLAlchemyError("transaction failed")
    if stage == "begin":
        transaction.__aenter__.side_effect = error
    elif stage == "patient":
        session.scalar.side_effect = error
    elif stage == "insert":
        session.scalar.side_effect = [STORED[0], error]
    elif stage == "lookup":
        session.scalar.side_effect = [STORED[0], None]
        session.execute.side_effect = error
    else:
        transaction.__aexit__.side_effect = ConnectionError("commit response lost")

    assert (
        asyncio.run(ingestion.ingest_event(READING, factory))
        is ingestion.IngestionOutcome.DB_FAILURE
    )
    factory.begin.assert_called_once_with()
    if stage in ("patient", "insert", "lookup"):
        assert transaction.__aexit__.await_args.args[1] is error


def test_commit_cancellation_propagates(ingestion, factory):
    factory.begin.return_value.__aexit__.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ingestion.ingest_event(READING, factory))


def test_replay_after_lost_commit_response(ingestion, factory):
    transaction = factory.begin.return_value
    session = transaction.__aenter__.return_value
    transaction.__aexit__.side_effect = [TimeoutError(), False]
    session.scalar.side_effect = [STORED[0], 42, STORED[0], None]
    session.execute.return_value.one_or_none.return_value = STORED

    async def replay():
        first = await ingestion.ingest_event(READING, factory)
        second = await ingestion.ingest_event(READING, factory)
        return first, second

    assert asyncio.run(replay()) == (
        ingestion.IngestionOutcome.DB_FAILURE,
        ingestion.IngestionOutcome.DUPLICATE,
    )
    assert factory.begin.call_count == 2
