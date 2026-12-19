"""Offline tests with synthetic clients and no model or service access."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import httpx
import pytest
from ollama import AsyncClient, EmbedResponse, ListResponse, ResponseError

from app.vector_db.ollama_embedding_provider import OllamaEmbeddingProvider
from app.vector_db.registry_ingestion import (
    EmbeddingIdentity,
    ProviderError,
    TransientProviderError,
)

NAME = "local/encoder:v1.2"
DIGEST = "a" * 64
EXPECTED = EmbeddingIdentity("ollama", NAME, DIGEST, 768)
MODEL = ListResponse.Model(model=NAME, digest=DIGEST)
CATALOG = ListResponse(models=[MODEL])
VECTOR = [0.125] * 768


@pytest.fixture
def client():
    return SimpleNamespace(
        _client=SimpleNamespace(timeout=httpx.Timeout(5)),
        list=AsyncMock(return_value=CATALOG),
        embed=AsyncMock(return_value=EmbedResponse(model=NAME, embeddings=[VECTOR])),
    )


@pytest.fixture
def provider(client):
    adapter = OllamaEmbeddingProvider(client, EXPECTED)
    asyncio.run(adapter.initialize())
    return adapter


def test_order_and_wire_contract():
    requests = []
    texts = tuple(f"chunk {i}" for i in range(32))
    vectors = [[i + 1.0] * 768 for i in range(32)]

    def respond(request):
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json=CATALOG.model_dump())
        assert json.loads(request.content) == {
            "model": NAME,
            "input": list(texts),
            "truncate": False,
        }
        return httpx.Response(200, json={"model": NAME, "embeddings": vectors})

    async def run():
        client = AsyncClient(
            host="http://offline.invalid",
            timeout=5,
            transport=httpx.MockTransport(respond),
            trust_env=False,
        )
        async with client._client:
            adapter = OllamaEmbeddingProvider(client, EXPECTED)
            with pytest.raises(ProviderError):
                _ = adapter.identity
            await adapter.initialize()
            assert adapter.identity == EXPECTED
            assert await adapter.embed(texts) == vectors
            assert adapter.identity == EXPECTED

    asyncio.run(run())
    tags = ("GET", "/api/tags")
    assert requests == [tags, tags, ("POST", "/api/embed"), tags]


@pytest.mark.parametrize("value", [None, 0, -1, float("inf"), float("nan"), True])
def test_finite_timeouts_required(client, value):
    client._client.timeout = httpx.Timeout(5, pool=value)
    with pytest.raises(ValueError):
        OllamaEmbeddingProvider(client, EXPECTED)
    client.list.assert_not_awaited()


@pytest.mark.parametrize(
    "change",
    [
        {"provider": "other"},
        {"dimension": 768.0},
        {"dimension": 512},
        {"model_name": "encoder"},
        {"model_name": "encoder:"},
        {"model_name": "encoder:v1:extra"},
        {"model_name": " encoder:v1"},
        {"model_sha256": "A" * 64},
        {"model_sha256": "sha256:" + DIGEST},
        {"model_sha256": "g" * 64},
    ],
)
def test_invalid_configuration(client, change):
    with pytest.raises(ValueError):
        OllamaEmbeddingProvider(client, replace(EXPECTED, **change))
    client.list.assert_not_awaited()


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        SimpleNamespace(models=None),
        ListResponse(models=[]),
        ListResponse(models=[MODEL, MODEL]),
        ListResponse(models=[ListResponse.Model(digest=DIGEST)]),
        ListResponse(models=[ListResponse.Model(model=NAME)]),
        ListResponse(models=[ListResponse.Model(model=NAME, digest="bad")]),
        ListResponse(models=[ListResponse.Model(model=NAME.upper(), digest=DIGEST)]),
        ListResponse(models=[ListResponse.Model(model="local/encoder", digest=DIGEST)]),
    ],
)
def test_failed_reinitialization_clears_identity(client, provider, metadata):
    client.list.return_value = metadata
    with pytest.raises(ProviderError):
        asyncio.run(provider.initialize())
    with pytest.raises(ProviderError):
        _ = provider.identity
    client.embed.assert_not_awaited()


@pytest.mark.parametrize("texts", [(), ("x",) * 33, (" ",), (None,), "text"])
def test_bad_batch_before_io(client, provider, texts):
    with pytest.raises(ValueError):
        asyncio.run(provider.embed(texts))
    client.list.assert_awaited_once()
    client.embed.assert_not_awaited()


@pytest.mark.parametrize("vectors", [None, [], [VECTOR, VECTOR], "x", {0: VECTOR}])
def test_invalid_cardinality_or_container(client, provider, vectors):
    client.embed.return_value = SimpleNamespace(model=NAME, embeddings=vectors)
    with pytest.raises(ProviderError):
        asyncio.run(provider.embed(("x",)))
    assert client.list.await_count == 3


@pytest.mark.parametrize(
    "phase", ["before", "after", "response", "missing_response_model"]
)
def test_identity_drift_requires_explicit_reinitialization(client, provider, phase):
    changed = ListResponse(models=[ListResponse.Model(model=NAME, digest="b" * 64)])
    if phase in ("before", "after"):
        client.list.side_effect = [changed] if phase == "before" else [CATALOG, changed]
    else:
        model = "local/encoder:v2" if phase == "response" else None
        client.embed.return_value = EmbedResponse(model=model, embeddings=[VECTOR])
    with pytest.raises(ProviderError) as caught:
        asyncio.run(provider.embed(("x",)))
    assert type(caught.value) is ProviderError
    assert client.embed.await_count == (0 if phase == "before" else 1)
    client.list.side_effect = None
    client.embed.return_value = EmbedResponse(model=NAME, embeddings=[VECTOR])
    calls = client.list.await_count
    with pytest.raises(ProviderError):
        _ = provider.identity
    with pytest.raises(ProviderError):
        asyncio.run(provider.embed(("x",)))
    assert client.list.await_count == calls
    asyncio.run(provider.initialize())
    assert asyncio.run(provider.embed(("x",))) == [VECTOR]


@pytest.mark.parametrize(
    "error,expected",
    [
        (httpx.ReadTimeout("late"), TimeoutError),
        (httpx.ConnectTimeout("late"), TimeoutError),
        (TimeoutError(), TimeoutError),
        (ConnectionError(), TransientProviderError),
        (httpx.ReadError("lost"), TransientProviderError),
        (httpx.RemoteProtocolError("lost"), TransientProviderError),
        (ResponseError("busy", 429), TransientProviderError),
        (ResponseError("busy", 502), TransientProviderError),
        (ResponseError("busy", 503), TransientProviderError),
        (ResponseError("busy", 504), TransientProviderError),
        (ResponseError("invalid", 400), ProviderError),
        (ResponseError("missing", 404), ProviderError),
        (ResponseError("unknown", 500), ProviderError),
        (json.JSONDecodeError("bad", "", 0), ProviderError),
        (RuntimeError("bug"), RuntimeError),
        (ValueError("bug"), ValueError),
    ],
)
def test_embedding_error_no_internal_retry(client, provider, error, expected):
    client.embed.side_effect = error
    with pytest.raises(expected) as caught:
        asyncio.run(provider.embed(("x",)))
    assert type(caught.value) is expected
    client.embed.assert_awaited_once_with(model=NAME, input=("x",), truncate=False)
    assert client.list.await_count == 2


def test_post_check_timeout_discards_result(client, provider):
    client.list.side_effect = [CATALOG, httpx.PoolTimeout("late")]
    with pytest.raises(TimeoutError):
        asyncio.run(provider.embed(("x",)))
    client.embed.assert_awaited_once()
    assert client.list.await_args_list == [call(), call(), call()]


@pytest.mark.parametrize("phase", ["initialize", "before", "embed", "after"])
def test_cancellation_propagates(client, phase):
    adapter = OllamaEmbeddingProvider(client, EXPECTED)
    entered = asyncio.Event()

    async def block(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    async def run():
        if phase != "initialize":
            await adapter.initialize()
        if phase == "embed":
            client.embed.side_effect = block
        else:

            async def listing():
                if phase == "after" and client.list.await_count == 2:
                    return CATALOG
                await block()

            client.list.side_effect = listing
        operation = (
            adapter.initialize() if phase == "initialize" else adapter.embed(("x",))
        )
        task = asyncio.create_task(operation)
        async with asyncio.timeout(1):
            await entered.wait()
            task.cancel("caller")
            with pytest.raises(asyncio.CancelledError, match="caller"):
                await task

    asyncio.run(run())
    assert client.embed.await_count == int(phase in ("embed", "after"))


def test_exact_tag_in_multi_model_catalog(client):
    other = ListResponse.Model(model="local/encoder:v1", digest="c" * 64)
    client.list.return_value = ListResponse(models=[other, MODEL])
    adapter = OllamaEmbeddingProvider(client, EXPECTED)
    asyncio.run(adapter.initialize())
    assert adapter.identity == EXPECTED


def test_client_schema_failure_is_terminal(client, provider):
    async def malformed(**kwargs):
        return EmbedResponse.model_validate({"model": NAME, "embeddings": [None]})

    client.embed.side_effect = malformed
    with pytest.raises(ProviderError) as caught:
        asyncio.run(provider.embed(("x",)))
    assert type(caught.value) is ProviderError
    client.embed.assert_awaited_once()


def test_unbounded_client_after_initialization(client, provider):
    client._client.timeout = httpx.Timeout(None)
    with pytest.raises(ValueError):
        asyncio.run(provider.embed(("x",)))
    client.list.assert_awaited_once()
    client.embed.assert_not_awaited()
