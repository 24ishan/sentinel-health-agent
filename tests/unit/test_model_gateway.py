"""Synthetic contracts only. No runtime wiring or provider transport."""

import asyncio
import json
from dataclasses import asdict, replace
from decimal import Decimal
from typing import NamedTuple
from uuid import UUID

import pytest

from app.backend.model_gateway.accounting import (
    Attempt,
    Cost,
    CostKind,
    Count,
    Currency,
    Outcome,
    Request,
    Source,
)
from app.backend.model_gateway.contracts import (
    GenerationProvider,
    Model,
    Operation,
    OrderedEmbeddingProvider,
)

ID = UUID("00000000-0000-4000-8000-000000000001")
OK = Attempt(
    ordinal=1,
    outcome=Outcome.SUCCESS,
    dispatched=True,
    effective=Model.LLAMA,
    elapsed_seconds=0.25,
)
REQUEST = Request(
    request_id=ID,
    requested=Model.DEFAULT,
    operation=Operation.GENERATE,
    outcome=Outcome.SUCCESS,
    elapsed_seconds=1.0,
    queue_seconds=0.0,
    attempts=(OK,),
)


class Echo:
    async def generate(self, payload):
        return payload


class Identity(NamedTuple):
    provider: str
    model_name: str
    model_sha256: str
    dimension: int


class Encoder:
    identity = Identity("synthetic", "encoder", "a" * 64, 1)

    async def embed(self, texts):
        return tuple((float(len(text)),) for text in texts)


def test_native_payloads_and_ordered_vectors():
    text: GenerationProvider[str, str] = Echo()
    structured: GenerationProvider[dict, dict] = Echo()
    encoder: OrderedEmbeddingProvider = Encoder()
    assert asyncio.run(text.generate("synthetic")) == "synthetic"
    for payload in ({"evidence": []}, {"tool_calls": [{"name": "example"}]}):
        assert asyncio.run(structured.generate(payload)) is payload
    assert asyncio.run(encoder.embed(("abc", "x"))) == ((3.0,), (1.0,))
    assert encoder.identity.dimension == 1


def test_multiple_attempts_share_one_parent():
    first = replace(OK, outcome=Outcome.TIMEOUT, effective=None, dispatched=None)
    record = replace(REQUEST, attempts=(first, replace(OK, ordinal=2)))
    assert record.request_id == ID
    assert record.requested is Model.DEFAULT
    assert [a.effective for a in record.attempts] == [None, Model.LLAMA]
    assert [a.ordinal for a in record.attempts] == [1, 2]
    assert record.outcome is Outcome.SUCCESS


@pytest.mark.parametrize(
    "outcome", [Outcome.FAILURE, Outcome.TIMEOUT, Outcome.CANCELLED]
)
def test_non_success(outcome):
    attempt = replace(OK, outcome=outcome, dispatched=False, effective=None)
    record = replace(REQUEST, outcome=outcome, attempts=(attempt,))
    assert record.attempts[0].outcome is record.outcome is outcome


def test_rejected_before_dispatch():
    assert not replace(REQUEST, attempts=(), outcome=Outcome.REJECTED).attempts
    with pytest.raises(ValueError):
        replace(REQUEST, outcome=Outcome.REJECTED)
    billed = Cost(CostKind.API_BILLED, Decimal("1"), Currency.USD, reconciled=True)
    with pytest.raises(ValueError):
        replace(OK, dispatched=False, outcome=Outcome.FAILURE, cost=billed)


@pytest.mark.parametrize(
    "updates",
    [
        {"attempts": ()},
        {"attempts": [OK]},
        {"attempts": ({"payload": "synthetic"},)},
        {"attempts": (replace(OK, ordinal=2),)},
        {"attempts": (OK, OK)},
        {"attempts": (replace(OK, outcome=Outcome.FAILURE),)},
        {"attempts": (replace(OK, effective=Model.NOMIC),)},
        {"requested": Model.NOMIC},
        {"request_id": UUID(int=0)},
        {"embedding_items": 1},
        {"queue_seconds": 2},
        {"elapsed_seconds": 0.1},
    ],
)
def test_invalid_request(updates):
    with pytest.raises(ValueError):
        replace(REQUEST, **updates)


def test_embedding_usage():
    attempt = replace(
        OK,
        effective=Model.NOMIC,
        input_tokens=Count(Source.ESTIMATED, 5),
        output_tokens=Count(Source.NA),
    )
    record = replace(
        REQUEST,
        operation=Operation.EMBED,
        requested=Model.NOMIC,
        embedding_items=2,
        attempts=(attempt,),
    )
    assert record.embedding_items == 2
    assert attempt.output_tokens.value is None
    with pytest.raises(ValueError):
        replace(record, embedding_items=True)
    with pytest.raises(ValueError):
        invalid = replace(attempt, output_tokens=Count(Source.REPORTED, 0))
        replace(record, attempts=(invalid,))


def test_zero_missing_and_independent_counts():
    attempt = replace(OK, input_tokens=Count(Source.REPORTED, 0))
    assert attempt.input_tokens.value == 0
    assert attempt.output_tokens == Count(Source.UNKNOWN)
    assert "total_tokens" not in asdict(attempt)
    partial = replace(OK, output_tokens=Count(Source.ESTIMATED, 1))
    assert partial.input_tokens.value is None


@pytest.mark.parametrize("value", [True, -1, 1.5, "1", None])
@pytest.mark.parametrize("source", [Source.REPORTED, Source.ESTIMATED])
def test_invalid_usage(source, value):
    with pytest.raises(ValueError):
        Count(source, value)


@pytest.mark.parametrize("source", [Source.UNKNOWN, Source.NA])
def test_absence_is_not_zero(source):
    with pytest.raises(ValueError):
        Count(source, 0)


@pytest.mark.parametrize("value", [True, -1, float("nan"), float("inf"), "0"])
def test_invalid_measurements(value):
    for field in ("elapsed_seconds", "provider_seconds", "local_energy_joules"):
        with pytest.raises(ValueError):
            replace(OK, **{field: value})
    for field in ("elapsed_seconds", "queue_seconds"):
        with pytest.raises(ValueError):
            replace(REQUEST, **{field: value})


def test_resource_and_cost_are_independent():
    attempt = replace(OK, provider_seconds=0.2, local_energy_joules=3.5)
    assert attempt.provider_seconds != attempt.elapsed_seconds
    assert attempt.cost.amount is None
    assert Cost(CostKind.NA).amount is None
    for kind in (CostKind.API_ESTIMATE, CostKind.LOCAL_ESTIMATE):
        cost = Cost(kind, Decimal("0.0001"), Currency.INR, 1)
        assert cost.amount == Decimal("0.0001")
        assert not cost.reconciled


@pytest.mark.parametrize(
    "updates",
    [
        {"kind": CostKind.UNKNOWN},
        {"kind": CostKind.NA},
        {"kind": CostKind.API_BILLED},
        {"currency": "USD"},
        {"currency": None},
        {"amount": 0.1},
        {"amount": Decimal("-1")},
        {"amount": Decimal("NaN")},
        {"amount": Decimal("Infinity")},
        {"pricing_revision": None},
        {"pricing_revision": True},
        {"pricing_revision": 0},
        {"reconciled": True},
    ],
)
def test_invalid_cost(updates):
    with pytest.raises(ValueError):
        replace(Cost(CostKind.API_ESTIMATE, Decimal(0), Currency.USD, 1), **updates)


@pytest.mark.parametrize(
    "updates",
    [
        {"ordinal": True},
        {"dispatched": False},
        {"dispatched": None},
        {"dispatched": 1},
        {"effective": Model.DEFAULT},
        {"elapsed_seconds": None},
        {"outcome": Outcome.REJECTED},
    ],
)
def test_invalid_attempt(updates):
    with pytest.raises(ValueError):
        replace(OK, **updates)


def test_content_free_boundary():
    marker = "synthetic-private-marker"
    for obj, field in (
        (REQUEST, "requested"),
        (REQUEST, "operation"),
        (REQUEST, "request_id"),
        (REQUEST, "outcome"),
        (OK, "effective"),
        (OK, "cost"),
        (OK, "input_tokens"),
        (Count(), "source"),
    ):
        with pytest.raises(ValueError) as error:
            replace(obj, **{field: marker})
        assert marker not in str(error.value)
    with pytest.raises(TypeError):
        replace(OK, payload={"message": marker})
    with pytest.raises((AttributeError, TypeError)):
        OK.payload = marker
    assert not hasattr(OK, "payload")
    serialized = json.loads(json.dumps(asdict(REQUEST), default=str))
    assert marker not in repr(REQUEST)
    assert set(serialized) == {
        "request_id",
        "operation",
        "requested",
        "outcome",
        "elapsed_seconds",
        "queue_seconds",
        "embedding_items",
        "attempts",
    }
    assert set(serialized["attempts"][0]) == {
        "ordinal",
        "outcome",
        "dispatched",
        "elapsed_seconds",
        "effective",
        "input_tokens",
        "output_tokens",
        "provider_seconds",
        "local_energy_joules",
        "cost",
        "fallback",
    }


@pytest.mark.parametrize(
    "fields",
    [
        {"provider_seconds": 0.1},
        {"local_energy_joules": 0},
        {"input_tokens": Count(Source.REPORTED, 0)},
        {"cost": Cost(CostKind.API_BILLED, Decimal(0), Currency.INR, reconciled=True)},
    ],
)
@pytest.mark.parametrize("dispatch", [False, None])
def test_provider_evidence_requires_known_dispatch(fields, dispatch):
    with pytest.raises(ValueError):
        replace(OK, dispatched=dispatch, outcome=Outcome.TIMEOUT, **fields)


def test_cancelled_attempt_can_end_in_logical_timeout():
    cancelled = replace(OK, outcome=Outcome.CANCELLED)
    replace(REQUEST, attempts=(cancelled,), outcome=Outcome.TIMEOUT)
    with pytest.raises(ValueError):
        replace(REQUEST, attempts=(cancelled, replace(OK, ordinal=2)))
