"""Offline transaction and privacy checks for Kafka rejections."""

import asyncio
import sys
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture(scope="module")
def service():
    tables = SimpleNamespace(
        POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        POSTGRES_PATIENTS_TABLE="patients",
        POSTGRES_MEDICAL_HISTORY_TABLE="medical_history",
    )
    with patch("dotenv.load_dotenv"), pytest.MonkeyPatch.context() as isolated:
        isolated.setitem(sys.modules, "app.utils.config", tables)
        from app.backend.services import rejection_persistence

        yield rejection_persistence


@pytest.fixture
def record(service):
    return dict(
        source_topic="synthetic",
        source_partition=0,
        source_offset=2**40,
        payload=b"\xffsynthetic-private",
        error_code=service.RejectionCode.INVALID_ENCODING,
    )


@pytest.fixture
def factory():
    factory = MagicMock()
    session = MagicMock(spec=AsyncSession)
    factory.begin.return_value.__aenter__.return_value = session
    session.scalar.return_value = 1
    session.execute.return_value = MagicMock()
    return factory


def test_only_sanitized_metadata_reaches_sql(service, record, factory, caplog):
    outcome = asyncio.run(service.persist_rejection(factory, **record))
    assert outcome is service.RejectionOutcome.INSERTED
    transaction = factory.begin.return_value
    transaction.__aexit__.assert_awaited_once_with(None, None, None)
    session = transaction.__aenter__.return_value
    params = session.scalar.await_args.args[0].compile().params
    assert params == dict(
        source_topic="synthetic",
        source_partition=0,
        source_offset=2**40,
        event_id=None,
        error_code="INVALID_ENCODING",
        payload_sha256=sha256(record["payload"]).hexdigest(),
    )
    assert "synthetic-private" not in caplog.text


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_topic", ""),
        ("source_topic", ".."),
        ("source_topic", "bad/topic"),
        ("source_topic", "a" * 250),
        ("source_partition", -1),
        ("source_partition", True),
        ("source_partition", 2**31),
        ("source_offset", -1),
        ("source_offset", False),
        ("source_offset", 2**63),
        ("error_code", "private detail"),
        ("event_id", "private detail"),
        ("payload", "private detail"),
    ],
)
def test_invalid_arguments_never_reach_database(service, record, factory, field, value):
    record[field] = value
    with pytest.raises(ValueError) as error:
        asyncio.run(service.persist_rejection(factory, **record))
    assert "private detail" not in str(error.value)
    factory.begin.assert_not_called()


@pytest.mark.parametrize(
    "stage", ["open", "insert", "lookup", "missing", "commit", "duplicate_commit"]
)
def test_database_failure_is_retryable(service, record, factory, stage, caplog):
    transaction = factory.begin.return_value
    session = transaction.__aenter__.return_value
    if stage == "open":
        transaction.__aenter__.side_effect = asyncpg.PostgresError("private detail")
    elif stage == "insert":
        session.scalar.side_effect = SQLAlchemyError("private detail")
    elif stage == "commit":
        transaction.__aexit__.side_effect = ConnectionError("private detail")
    else:
        session.scalar.return_value = None
        if stage == "lookup":
            session.execute.side_effect = SQLAlchemyError("private detail")
        elif stage == "missing":
            session.execute.return_value.one_or_none.return_value = None
        else:
            session.execute.return_value.one_or_none.return_value = (
                None,
                "INVALID_ENCODING",
                sha256(record["payload"]).hexdigest(),
            )
            transaction.__aexit__.side_effect = TimeoutError("private detail")
    outcome = asyncio.run(service.persist_rejection(factory, **record))
    assert outcome is service.RejectionOutcome.DB_FAILURE
    assert "private detail" not in caplog.text
    if stage in ("insert", "lookup"):
        assert transaction.__aexit__.await_args.args[0] is SQLAlchemyError


@pytest.mark.parametrize("stage", ["insert", "commit"])
def test_cancellation_propagates(service, record, factory, stage):
    transaction = factory.begin.return_value
    if stage == "insert":
        transaction.__aenter__.return_value.scalar.side_effect = (
            asyncio.CancelledError()
        )
    else:
        transaction.__aexit__.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.persist_rejection(factory, **record))


def test_lost_commit_response_then_same_record(service, factory, record):
    transaction = factory.begin.return_value
    session = transaction.__aenter__.return_value
    record["event_id"] = uuid4()
    session.scalar.side_effect = [1, None]
    transaction.__aexit__.side_effect = [ConnectionError(), False]
    session.execute.return_value.one_or_none.return_value = (
        record["event_id"],
        record["error_code"].value,
        sha256(record["payload"]).hexdigest(),
    )
    assert (
        asyncio.run(service.persist_rejection(factory, **record))
        is service.RejectionOutcome.DB_FAILURE
    )
    assert (
        asyncio.run(service.persist_rejection(factory, **record))
        is service.RejectionOutcome.DUPLICATE
    )
