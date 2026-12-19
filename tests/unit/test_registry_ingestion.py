"""Offline orchestration checks with synthetic PDF bytes and service doubles."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from itertools import repeat
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pypdf
import pytest

from test_document_preparation import pdf_bytes
from app.vector_db import registry_ingestion as ingestion
from app.vector_db.document_preparation import (
    PdfSource,
    PreparationConfig,
    PreparationError,
)
from app.vector_db.registry_contracts import IndexConfiguration
from app.vector_db.registry_ingestion import (
    EmbeddingIdentity,
    IngestionFailure,
    IngestionRequest,
    ProviderError,
    RegistryIngestion,
    TransientProviderError,
)
from app.vector_db.registry_publication import PublicationResult, PublicationStatus
from app.vector_db.registry_reservations import (
    IndexLease,
    Reservation,
    ReservationStatus,
)
from app.vector_db.registry_staging import StagingRejected

CONFIG = IndexConfiguration(
    preparation=PreparationConfig(),
    parser_name="pypdf",
    parser_version=pypdf.__version__,
    embedding_provider="synthetic",
    model_name="fake",
    model_sha256="a" * 64,
)
IDENTITY = EmbeddingIdentity("synthetic", "fake", "a" * 64, 768)
VECTOR = [0.125] * 768


@pytest.fixture
def item(tmp_path):
    path = tmp_path / "temporary"
    path.write_bytes(pdf_bytes("sample"))
    return IngestionRequest(uuid4(), PdfSource(path, "guide.pdf"), CONFIG)


@pytest.fixture
def services():
    reserve, stage, publish = AsyncMock(), AsyncMock(), AsyncMock()
    provider = Mock(identity=IDENTITY, embed=AsyncMock(return_value=[VECTOR]))
    lease = IndexLease(uuid4(), 1, 0, datetime.now(timezone.utc), uuid4())
    reserve.reserve.return_value = Reservation(
        ReservationStatus.ACQUIRED, uuid4(), lease.index_id, lease
    )
    reserve.mark_failed.return_value = True
    stage.renew.return_value = lease
    publish.publish.return_value = PublicationResult(PublicationStatus.PUBLISHED, 1)
    return reserve, stage, publish, provider


@pytest.mark.parametrize(
    "options",
    [
        {"batch_attempts": 0},
        {"batch_attempts": 3},
        {"batch_attempts": True},
        {"call_timeout": 0},
        {"call_timeout": float("nan")},
        {"document_timeout": float("inf")},
    ],
)
def test_policy(services, options):
    with pytest.raises(ValueError):
        RegistryIngestion(*services, **options)


def test_preflight_before_preparation(services, item, monkeypatch):
    coordinator = RegistryIngestion(*services)
    monkeypatch.setattr(
        ingestion, "prepare_pdf", lambda *_: pytest.fail("unexpected read")
    )
    for batch in (
        [item, replace(item, source=replace(item.source, source_name="other.pdf"))],
        repeat(item),
    ):
        with pytest.raises(ValueError):
            asyncio.run(coordinator.ingest_batch(batch))
    assert asyncio.run(coordinator.ingest_batch([])) == []
    with pytest.raises(ValueError):
        replace(item, retry=True)
    with pytest.raises(ValueError):
        replace(item, retry=True, expected_content_sha256="bad")
    with pytest.raises(TypeError):
        replace(item, document_id="source.pdf")


def test_ordered_batch_and_independent_failures(services, item):
    reserve, stage, publish, provider = services
    missing = replace(
        item,
        document_id=uuid4(),
        source=replace(item.source, path=item.source.path.with_name("missing")),
    )
    provider.embed.side_effect = [ProviderError(), [VECTOR]]
    batch = [item, missing, replace(item, document_id=uuid4())]
    results = asyncio.run(RegistryIngestion(*services).ingest_batch(batch))
    assert [result.document_id for result in results] == [r.document_id for r in batch]
    assert [result.status for result in results] == [
        IngestionFailure.PROVIDER_FAILED,
        PreparationError.READ_FAILED,
        PublicationStatus.PUBLISHED,
    ]
    assert reserve.reserve.await_count == 2
    assert reserve.mark_failed.await_count == publish.publish.await_count == 1


@pytest.mark.parametrize(
    "change",
    [
        {"parser_name": "other"},
        {"parser_version": "0"},
        {"embedding_provider": "other"},
        {"model_name": "other"},
        {"model_sha256": "b" * 64},
    ],
)
def test_config_mismatch_before_ownership(services, item, change):
    result = asyncio.run(
        RegistryIngestion(*services).ingest_one(
            replace(item, config=replace(CONFIG, **change))
        )
    )
    assert result.status == (
        IngestionFailure.PARSER_MISMATCH
        if next(iter(change)).startswith("parser")
        else IngestionFailure.MODEL_MISMATCH
    )
    services[0].reserve.assert_not_awaited()
    services[3].embed.assert_not_awaited()


def test_retry_snapshot(services, item):
    reserve, _, _, _ = services
    digest = sha256(item.source.path.read_bytes()).hexdigest()
    retry = replace(item, retry=True, expected_content_sha256=digest)
    coordinator = RegistryIngestion(*services)
    assert (
        asyncio.run(coordinator.ingest_one(retry)).status == PublicationStatus.PUBLISHED
    )
    assert reserve.reserve.await_args.kwargs == {"retry": True}
    item.source.path.write_bytes(pdf_bytes("changed"))
    assert (
        asyncio.run(coordinator.ingest_one(retry)).status
        == IngestionFailure.SOURCE_CHANGED
    )
    assert reserve.reserve.await_count == 1


@pytest.mark.parametrize(
    "status", [s for s in ReservationStatus if s != ReservationStatus.ACQUIRED]
)
def test_short_circuit(services, item, status):
    reserve, stage, publish, provider = services
    reserve.reserve.return_value = Reservation(status, uuid4(), uuid4())
    result = asyncio.run(RegistryIngestion(*services).ingest_one(item))
    assert result.status is status
    stage.begin.assert_not_awaited()
    provider.embed.assert_not_awaited()
    publish.publish.assert_not_awaited()


@pytest.mark.parametrize(
    "response",
    [None, [], [VECTOR, VECTOR], [[0] * 768], [[float("inf")] * 768], [[1]], [None]],
)
def test_bad_response(services, item, response):
    reserve, stage, publish, provider = services
    provider.embed.return_value = response
    result = asyncio.run(RegistryIngestion(*services).ingest_one(item))
    assert result.status == IngestionFailure.INVALID_RESPONSE
    stage.store_batch.assert_not_awaited()
    publish.publish.assert_not_awaited()
    reserve.mark_failed.assert_awaited_once()


def test_renew_each_attempt_and_before_publication(services, item):
    _, stage, publish, provider = services
    events = []

    async def renew(target):
        events.append("renew")
        return target.lease

    async def embed(texts):
        events.append("embed")
        if provider.embed.await_count == 1:
            raise TransientProviderError()
        return [VECTOR]

    stage.renew.side_effect = renew
    stage.store_batch.side_effect = lambda *_: events.append("store")
    provider.embed.side_effect = embed
    publish.publish.side_effect = lambda *_: (
        events.append("publish") or PublicationResult(PublicationStatus.PUBLISHED, 1)
    )
    asyncio.run(RegistryIngestion(*services).ingest_one(item))
    assert events == ["renew", "embed", "renew", "embed", "store", "renew", "publish"]


def test_model_drift(services, item):
    reserve, stage, publish, provider = services

    async def drift(texts):
        provider.identity = replace(IDENTITY, model_sha256="f" * 64)
        return [VECTOR]

    provider.embed.side_effect = drift
    result = asyncio.run(RegistryIngestion(*services).ingest_one(item))
    assert result.status == IngestionFailure.MODEL_MISMATCH
    stage.store_batch.assert_not_awaited()
    publish.publish.assert_not_awaited()
    reserve.mark_failed.assert_awaited_once()


@pytest.mark.parametrize(
    "error,attempts", [(ProviderError(), 1), (TransientProviderError(), 2)]
)
def test_retry_limit(services, item, error, attempts):
    services[3].embed.side_effect = error
    result = asyncio.run(RegistryIngestion(*services).ingest_one(item))
    assert result.status == IngestionFailure.PROVIDER_FAILED
    assert services[3].embed.await_count == attempts


async def stall(texts):
    await asyncio.Event().wait()


def test_call_timeout(services, item):
    services[3].embed.side_effect = stall
    result = asyncio.run(
        RegistryIngestion(*services, call_timeout=0.02).ingest_one(item)
    )
    assert result.status == IngestionFailure.PROVIDER_TIMEOUT
    services[3].embed.assert_awaited_once()
    services[0].mark_failed.assert_awaited_once()


def test_document_deadline(services, item):
    services[3].embed.side_effect = stall
    with pytest.raises(TimeoutError):
        asyncio.run(
            RegistryIngestion(*services, document_timeout=0.05).ingest_one(item)
        )
    services[0].mark_failed.assert_not_awaited()
    services[2].publish.assert_not_awaited()


@pytest.mark.parametrize("error", [ProviderError, TransientProviderError, TimeoutError])
@pytest.mark.parametrize("trigger", ["caller", "document", "call"])
def test_provider_translates_cancellation(services, item, trigger, error):
    reserve, stage, publish, provider = services

    async def embed(texts):
        if provider.embed.await_count > 1:
            pytest.fail("unexpected retry or later document")
        if trigger == "caller":
            asyncio.get_running_loop().call_soon(asyncio.current_task().cancel)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            raise error() from exc

    provider.embed.side_effect = embed
    if trigger == "call":
        result = asyncio.run(
            RegistryIngestion(*services, call_timeout=0.02).ingest_one(item)
        )
        assert result.status == IngestionFailure.PROVIDER_TIMEOUT
        reserve.mark_failed.assert_awaited_once_with(stage.renew.return_value)
    else:
        coordinator = RegistryIngestion(*services, document_timeout=0.1)
        batch = [item, replace(item, document_id=uuid4())]
        with pytest.raises(
            asyncio.CancelledError if trigger == "caller" else TimeoutError
        ):
            asyncio.run(coordinator.ingest_batch(batch))
        reserve.mark_failed.assert_not_awaited()
    reserve.reserve.assert_awaited_once()
    stage.renew.assert_awaited_once()
    provider.embed.assert_awaited_once()
    stage.store_batch.assert_not_awaited()
    publish.publish.assert_not_awaited()


@pytest.mark.parametrize("budget", ["call_timeout", "document_timeout"])
def test_deadline_passed_before_timer_callback(services, item, monkeypatch, budget):
    reserve, stage, publish, provider = services

    async def embed(texts):
        loop = asyncio.get_running_loop()
        # Simulate provider work that held the loop past the deadline.
        monkeypatch.setattr(loop, "time", Mock(return_value=loop.time() + 2))
        raise TransientProviderError()

    provider.embed.side_effect = embed
    coordinator = RegistryIngestion(*services, **{budget: 1})
    if budget == "document_timeout":
        with pytest.raises(TimeoutError):
            asyncio.run(coordinator.ingest_one(item))
        reserve.mark_failed.assert_not_awaited()
    else:
        result = asyncio.run(coordinator.ingest_one(item))
        assert result.status == IngestionFailure.PROVIDER_TIMEOUT
        reserve.mark_failed.assert_awaited_once()
    provider.embed.assert_awaited_once()
    stage.renew.assert_awaited_once()
    stage.store_batch.assert_not_awaited()
    publish.publish.assert_not_awaited()


@pytest.mark.parametrize(
    "error", [ValueError("bug"), RuntimeError("bug"), asyncio.CancelledError()]
)
def test_unexpected_provider_failure_propagates(services, item, error):
    services[3].embed.side_effect = error
    with pytest.raises(type(error)):
        asyncio.run(RegistryIngestion(*services).ingest_one(item))
    services[0].mark_failed.assert_not_awaited()
    services[2].publish.assert_not_awaited()


def test_lost_ownership_before_publication(services, item):
    reserve, stage, publish, _ = services
    stage.renew.side_effect = [reserve.reserve.return_value.lease, StagingRejected()]
    result = asyncio.run(RegistryIngestion(*services).ingest_one(item))
    assert result.status == IngestionFailure.STAGING_REJECTED
    reserve.mark_failed.assert_not_awaited()
    publish.publish.assert_not_awaited()


@pytest.mark.parametrize("step", ["reserve", "store_batch", "publish"])
def test_uncertain_database_outcomes_propagate(services, item, step):
    reserve, stage, publish, _ = services
    operation = {
        "reserve": reserve.reserve,
        "store_batch": stage.store_batch,
        "publish": publish.publish,
    }[step]
    operation.side_effect = TimeoutError("unknown commit")
    with pytest.raises(TimeoutError, match="unknown commit"):
        asyncio.run(RegistryIngestion(*services).ingest_one(item))
    reserve.mark_failed.assert_not_awaited()


@pytest.mark.parametrize("document_budget", [False, True])
def test_late_provider_result_is_not_staged(services, item, document_budget):
    reserve, stage, publish, provider = services

    async def late(texts):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return [VECTOR]

    provider.embed.side_effect = late
    if document_budget:
        with pytest.raises(TimeoutError):
            asyncio.run(
                RegistryIngestion(*services, document_timeout=0.05).ingest_one(item)
            )
        reserve.mark_failed.assert_not_awaited()
    else:
        result = asyncio.run(
            RegistryIngestion(*services, call_timeout=0.02).ingest_one(item)
        )
        assert result.status == IngestionFailure.PROVIDER_TIMEOUT
        reserve.mark_failed.assert_awaited_once()
    stage.store_batch.assert_not_awaited()
    publish.publish.assert_not_awaited()


@pytest.mark.parametrize(
    "drift,status",
    [
        (True, IngestionFailure.PROVIDER_FAILED),
        (False, IngestionFailure.INVALID_RESPONSE),
    ],
)
def test_ollama_batch_rejected_before_staging(services, item, drift, status):
    import httpx
    from ollama import EmbedResponse, ListResponse

    from app.vector_db.ollama_embedding_provider import OllamaEmbeddingProvider

    reserve, stage, publish, client = services
    config = replace(CONFIG, embedding_provider="ollama", model_name="encoder:v1")
    expected = replace(IDENTITY, provider="ollama", model_name=config.model_name)
    model = ListResponse.Model(model=config.model_name, digest=config.model_sha256)
    catalog = ListResponse(models=[model])
    changed = ListResponse.Model(model=config.model_name, digest="f" * 64)
    client._client.timeout = httpx.Timeout(5)
    client.list = AsyncMock(
        side_effect=[
            catalog,
            catalog,
            ListResponse(models=[changed]) if drift else catalog,
        ]
    )
    client.embed.return_value = EmbedResponse(
        model=config.model_name, embeddings=[VECTOR if drift else [0.0] * 768]
    )
    adapter = OllamaEmbeddingProvider(client, expected)
    asyncio.run(adapter.initialize())
    coordinator = RegistryIngestion(reserve, stage, publish, adapter)
    result = asyncio.run(coordinator.ingest_one(replace(item, config=config)))
    assert result.status == status
    client.embed.assert_awaited_once()
    reserve.mark_failed.assert_awaited_once_with(stage.renew.return_value)
    stage.store_batch.assert_not_awaited()
    publish.publish.assert_not_awaited()
