"""Offline validation and transaction exit tests for the enrichment store."""

import asyncio
import sys
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

with patch("dotenv.load_dotenv"):
    from app.backend.services.enrichment_store import (
        ClaimedJob,
        EnrichmentStore,
        ErrorCode,
        Finalization,
        StoreFailure,
    )

LEASE = timedelta(minutes=3)
NOW = datetime.now(timezone.utc)
JOB = ClaimedJob(1, uuid4(), NOW, "synthetic", 110, "WARNING", 1, uuid4(), NOW + LEASE)


@pytest.fixture
def factory():
    tables = SimpleNamespace(
        POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        POSTGRES_MEDICAL_HISTORY_TABLE="medical_history",
        POSTGRES_PATIENTS_TABLE="patients",
    )
    with patch.dict(sys.modules, {"app.utils.config": tables}):
        sessions = MagicMock()
        session = MagicMock(spec=AsyncSession)
        sessions.begin.return_value.__aenter__.return_value = session
        session.scalar.side_effect = [1, "COMPLETED"]
        session.execute.return_value = MagicMock()
        session.scalars.return_value = MagicMock()
        session.execute.return_value.one.return_value = (
            1,
            JOB.event_id,
            NOW,
            "synthetic",
            110,
            "WARNING",
            1,
            JOB.lease_token,
            NOW + LEASE,
        )
        yield sessions


@pytest.fixture
def store(factory):
    return EnrichmentStore(factory, max_attempts=3, lease_duration=LEASE)


@pytest.mark.parametrize(
    "attempts,duration", [(0, LEASE), (True, LEASE), (3, LEASE * 0)]
)
def test_invalid_budget(factory, attempts, duration):
    with pytest.raises(ValueError):
        EnrichmentStore(factory, max_attempts=attempts, lease_duration=duration)


@pytest.mark.parametrize("advice", [None, "", "  \t\n"])
def test_blank_advice_rejected(store, factory, advice):
    with pytest.raises(ValueError):
        asyncio.run(store.complete(JOB, advice))
    factory.begin.assert_not_called()


def test_invalid_transitions_do_not_open_session(store, factory):
    for operation in (
        store.fail(JOB, "raw exception"),
        store.retry(JOB, "PATIENT_MISSING", LEASE),
        store.retry(JOB, ErrorCode.TIMEOUT, timedelta(0)),
        store.terminalize_exhausted(limit=0),
    ):
        with pytest.raises(ValueError):
            asyncio.run(operation)
    factory.begin.assert_not_called()


def test_committed_snapshot(store, factory):
    job = asyncio.run(store.claim())
    assert job == JOB
    factory.begin.return_value.__aexit__.assert_awaited_once_with(None, None, None)
    with pytest.raises(FrozenInstanceError):
        job.attempts = 7


@pytest.mark.parametrize("locked,updated", [(None, None), (1, None), (1, "COMPLETED")])
def test_no_unconditional_fallback(store, factory, locked, updated):
    session = factory.begin.return_value.__aenter__.return_value
    session.scalar.side_effect = [locked, updated]
    result = asyncio.run(store.complete(JOB, "advice"))
    assert result is (
        Finalization.COMPLETED if updated else Finalization.OWNERSHIP_LOST
    )
    assert session.scalar.await_count == (2 if locked else 1)
    session.execute.assert_not_awaited()


@pytest.mark.parametrize("operation", ["claim", "complete", "retry", "fail", "sweep"])
@pytest.mark.parametrize("stage", ["begin", "statement", "commit", "cancel"])
def test_unconfirmed_transaction(store, factory, operation, stage):
    transaction = factory.begin.return_value
    session = transaction.__aenter__.return_value
    session.scalars.return_value.all.return_value = []
    if stage == "begin":
        transaction.__aenter__.side_effect = SQLAlchemyError()
    elif stage == "statement":
        session.scalar.side_effect = session.scalars.side_effect = SQLAlchemyError()
    elif stage == "commit":
        transaction.__aexit__.side_effect = ConnectionError("commit response lost")
    else:
        transaction.__aexit__.side_effect = asyncio.CancelledError()

    call = {
        "claim": store.claim,
        "complete": lambda: store.complete(JOB, "advice"),
        "retry": lambda: store.retry(JOB, ErrorCode.TIMEOUT, LEASE),
        "fail": lambda: store.fail(JOB, ErrorCode.PATIENT_MISSING),
        "sweep": lambda: store.terminalize_exhausted(limit=2),
    }[operation]
    if stage == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(call())
    else:
        assert asyncio.run(call()) is StoreFailure.DB_FAILURE
    factory.begin.assert_called_once_with()
    if stage in ("commit", "cancel"):
        transaction.__aexit__.assert_awaited_once_with(None, None, None)
