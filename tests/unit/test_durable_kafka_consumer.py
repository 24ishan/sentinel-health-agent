"""Offline Kafka record handling, with no broker or database connections."""

import asyncio
import json
import logging
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import asyncpg
import pytest
from sqlalchemy.exc import SQLAlchemyError


@pytest.fixture(scope="module")
def handler():
    with patch("dotenv.load_dotenv"):
        from app.backend.services import durable_kafka_consumer

    return durable_kafka_consumer


@pytest.fixture
def record():
    return SimpleNamespace(
        topic="synthetic-readings",
        partition=3,
        offset=2**40,
        value=(
            b' { "event_id": "ABCDEFAB-1234-4ABC-8ABC-0123456789AB", '
            b'"patient_id":"synthetic-1","timestamp":"2026-01-01T00:00:00Z",'
            b'"status":"WARNING","heart_rate":110 }\n'
        ),
    )


@pytest.fixture
def services(handler, monkeypatch):
    ingest = AsyncMock()
    reject = AsyncMock()
    monkeypatch.setattr(handler, "ingest_event", ingest)
    monkeypatch.setattr(handler, "persist_rejection", reject)
    return ingest, reject


def test_only_explicit_success_is_eligible(handler):
    assert [outcome for outcome in handler.RecordOutcome if outcome.ack_eligible] == [
        handler.RecordOutcome.ACK_ELIGIBLE
    ]


@pytest.mark.parametrize(
    "result,expected",
    [
        ("INSERTED", "ACK_ELIGIBLE"),
        ("DUPLICATE", "ACK_ELIGIBLE"),
        ("IGNORED_NORMAL", "ACK_ELIGIBLE"),
        ("DB_FAILURE", "RETRY_DB_FAILURE"),
    ],
)
def test_direct_ingestion_outcome(handler, record, services, result, expected):
    ingest, reject = services
    factory = MagicMock()
    ingest.return_value = handler.IngestionOutcome[result]
    outcome = asyncio.run(handler.handle_record(record, factory))
    assert outcome is handler.RecordOutcome[expected]
    ingest.assert_awaited_once_with(json.loads(record.value), factory)
    reject.assert_not_awaited()


@pytest.mark.parametrize(
    "ingestion,code",
    [
        ("INVALID_EVENT", "INVALID_EVENT"),
        ("CONFLICT", "EVENT_ID_CONFLICT"),
    ],
)
@pytest.mark.parametrize(
    "rejection,expected",
    [
        ("INSERTED", "ACK_ELIGIBLE"),
        ("DUPLICATE", "ACK_ELIGIBLE"),
        ("DB_FAILURE", "RETRY_DB_FAILURE"),
        ("CONFLICT", "REJECTION_CONFLICT"),
    ],
)
def test_rejection_controls_eligibility(
    handler, record, services, ingestion, code, rejection, expected
):
    ingest, reject = services
    factory = MagicMock()
    original = record.value
    ingest.return_value = handler.IngestionOutcome[ingestion]
    reject.return_value = handler.RejectionOutcome[rejection]
    outcome = asyncio.run(handler.handle_record(record, factory))
    assert outcome is handler.RecordOutcome[expected]
    ingest.assert_awaited_once_with(json.loads(original), factory)
    reject.assert_awaited_once_with(
        factory,
        source_topic="synthetic-readings",
        source_partition=3,
        source_offset=2**40,
        payload=original,
        event_id=UUID("abcdefab-1234-4abc-8abc-0123456789ab"),
        error_code=handler.RejectionCode[code],
    )
    assert reject.await_args.kwargs["payload"] is original


@pytest.mark.parametrize(
    "value,code",
    [
        (b"\xff", "INVALID_ENCODING"),
        (b"\xc3", "INVALID_ENCODING"),
        (b"", "MALFORMED_JSON"),
        (b'{"event_id":', "MALFORMED_JSON"),
        (b'{"value": NaN}', "MALFORMED_JSON"),
        (b"Infinity", "MALFORMED_JSON"),
        (b"-Infinity", "MALFORMED_JSON"),
        (b"[" * 5000 + b"]" * 5000, "MALFORMED_JSON"),
        (b"null", "INVALID_EVENT"),
        (b"true", "INVALID_EVENT"),
        (b"42", "INVALID_EVENT"),
        (b'"text"', "INVALID_EVENT"),
        (b"[]", "INVALID_EVENT"),
    ],
)
def test_decode_rejections_retain_raw_bytes(handler, record, services, value, code):
    ingest, reject = services
    record.value = value
    factory = MagicMock()
    reject.return_value = handler.RejectionOutcome.INSERTED
    assert asyncio.run(handler.handle_record(record, factory)).ack_eligible
    ingest.assert_not_awaited()
    reject.assert_awaited_once_with(
        factory,
        source_topic=record.topic,
        source_partition=record.partition,
        source_offset=record.offset,
        payload=value,
        event_id=None,
        error_code=handler.RejectionCode[code],
    )


def test_tombstone_fingerprint_policy(handler, record, services):
    ingest, reject = services
    reject.return_value = handler.RejectionOutcome.DUPLICATE
    marker = b"\xffsentinel:kafka-tombstone:v1"
    for value in (None, None, b"", b"null", marker):
        record.value = value
        assert asyncio.run(handler.handle_record(record, MagicMock())).ack_eligible
        assert record.value is value
    ingest.assert_not_awaited()
    metadata = [
        (call.kwargs["error_code"].name, sha256(call.kwargs["payload"]).hexdigest())
        for call in reject.await_args_list
    ]
    assert metadata[0] == metadata[1] == ("INVALID_EVENT", sha256(marker).hexdigest())
    assert metadata[2] == ("MALFORMED_JSON", sha256(b"").hexdigest())
    assert metadata[3] == ("INVALID_EVENT", sha256(b"null").hexdigest())
    assert metadata[4] == ("INVALID_ENCODING", sha256(marker).hexdigest())


@pytest.mark.parametrize("value", ["{}", {}, 0, bytearray(b"{}"), object()])
def test_no_fabricated_bytes_for_unexpected_types(handler, record, services, value):
    ingest, reject = services
    record.value = value
    outcome = asyncio.run(handler.handle_record(record, MagicMock()))
    assert outcome is handler.RecordOutcome.UNSUPPORTED_PAYLOAD
    ingest.assert_not_awaited()
    reject.assert_not_awaited()


@pytest.mark.parametrize(
    "value", [b"{}", b'{"event_id":123}', b'{"event_id":"invalid"}']
)
def test_real_validation_rejects_missing_or_bad_identity(handler, record, value):
    record.value = value
    factory = MagicMock()
    with patch.object(
        handler, "persist_rejection", return_value=handler.RejectionOutcome.DB_FAILURE
    ) as reject:
        assert (
            asyncio.run(handler.handle_record(record, factory))
            is handler.RecordOutcome.RETRY_DB_FAILURE
        )
    factory.begin.assert_not_called()
    assert reject.await_args.kwargs["event_id"] is None
    assert reject.await_args.kwargs["error_code"] is handler.RejectionCode.INVALID_EVENT


def test_real_normal_validation_avoids_database(handler, record):
    record.value = json.dumps(
        dict(json.loads(record.value), status="NORMAL", heart_rate=80)
    ).encode()
    factory = MagicMock()
    assert asyncio.run(handler.handle_record(record, factory)).ack_eligible
    factory.begin.assert_not_called()


@pytest.mark.parametrize("stage", ["ingest", "reject"])
@pytest.mark.parametrize(
    "error",
    [SQLAlchemyError, ConnectionError, asyncpg.PostgresError, asyncpg.InterfaceError],
)
def test_database_exceptions_are_retryable_and_private(
    handler, record, services, stage, error, caplog
):
    caplog.set_level(logging.DEBUG)
    ingest, reject = services
    if stage == "ingest":
        ingest.side_effect = error("private detail")
    else:
        record.value = b"synthetic-1 invalid json"
        reject.side_effect = error("private detail")
    outcome = asyncio.run(handler.handle_record(record, MagicMock()))
    assert outcome is handler.RecordOutcome.RETRY_DB_FAILURE
    assert "private detail" not in caplog.text
    assert "synthetic-1" not in caplog.text
    if stage == "ingest":
        reject.assert_not_awaited()
    else:
        ingest.assert_not_awaited()


@pytest.mark.parametrize("stage", ["ingest", "reject"])
def test_cancellation_propagates(handler, record, services, stage):
    ingest, reject = services
    if stage == "ingest":
        ingest.side_effect = asyncio.CancelledError()
    else:
        ingest.return_value = handler.IngestionOutcome.CONFLICT
        reject.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(handler.handle_record(record, MagicMock()))
    if stage == "ingest":
        reject.assert_not_awaited()


@pytest.mark.parametrize("stage", ["ingest", "reject"])
def test_unrecognized_outcome_fails_closed(handler, record, services, stage):
    ingest, reject = services
    ingest.return_value = (
        None if stage == "ingest" else handler.IngestionOutcome.INVALID_EVENT
    )
    reject.return_value = None
    with pytest.raises(RuntimeError, match="Unexpected .* outcome"):
        asyncio.run(handler.handle_record(record, MagicMock()))
