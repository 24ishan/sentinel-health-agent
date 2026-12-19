"""Standalone query tests with synthetic embeddings and no database."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.vector_db.registry_hybrid import HybridHit
from app.vector_db.registry_ingestion import (
    EmbeddingIdentity,
    ProviderError,
    TransientProviderError,
)
from app.vector_db.registry_query import RegistryHybridQuery, RegistryQuery
from app.vector_db.registry_retrieval import RetrievedChunk
from app.vector_db.registry_staging import _float32

EXPECTED = EmbeddingIdentity("synthetic", "test:v1", "a" * 64, 768)
VECTOR = [0.1] * 768
HITS = (Mock(spec=RetrievedChunk), Mock(spec=RetrievedChunk))
INVALID = [
    None,
    replace(EXPECTED, provider=" "),
    replace(EXPECTED, model_name=""),
    replace(EXPECTED, model_sha256="A" * 64),
    replace(EXPECTED, dimension=512),
    replace(EXPECTED, dimension=768.0),
]


class SyntheticProvider:
    def __init__(self):
        self.get_identity = Mock(return_value=EXPECTED)
        self.embed = AsyncMock(return_value=[VECTOR])
        self.initialize = AsyncMock()

    @property
    def identity(self):
        return self.get_identity()


@pytest.fixture(params=[RegistryQuery, RegistryHybridQuery])
def query_type(request):
    return request.param


@pytest.fixture
def deps():
    provider = SyntheticProvider()
    reader = Mock(search=AsyncMock(return_value=HITS))
    return provider, reader


def assert_unused(deps):
    provider, reader = deps
    provider.get_identity.assert_not_called()
    provider.embed.assert_not_called()
    reader.search.assert_not_called()


@pytest.mark.parametrize("identity", INVALID)
def test_expected_identity(query_type, deps, identity):
    with pytest.raises((ValueError, TypeError)):
        query_type(*deps, identity)
    assert_unused(deps)


@pytest.mark.parametrize(
    "timeout", [True, 0, -1, None, "1", float("inf"), float("nan")]
)
def test_timeout_validation(query_type, deps, timeout):
    with pytest.raises(ValueError):
        query_type(*deps, EXPECTED, request_timeout=timeout)
    assert_unused(deps)


@pytest.mark.parametrize(
    "query", [None, b"x", "", " \t", "a\x00", "\ud800", "x" * 4097]
)
def test_query_validation(query_type, deps, query):
    with pytest.raises(ValueError):
        asyncio.run(query_type(*deps, EXPECTED).search_text(query))
    assert_unused(deps)


@pytest.mark.parametrize("limit", [False, True, 0, 33, 1.0, "5", None])
def test_limit_validation(query_type, deps, limit):
    with pytest.raises(ValueError):
        asyncio.run(query_type(*deps, EXPECTED).search_text("x", limit))
    assert_unused(deps)


@pytest.mark.parametrize("hits,options", [(HITS, ()), ((), (1,)), (HITS, (32,))])
def test_raw_query_and_unmodified_results(deps, hits, options):
    provider, reader = deps
    reader.search.return_value = hits
    provider.get_identity.return_value = replace(EXPECTED)
    query = " \t" + "é" * 4093 + "\n"
    result = asyncio.run(RegistryQuery(*deps, EXPECTED).search_text(query, *options))
    assert result is hits
    assert provider.get_identity.call_count == 2
    provider.initialize.assert_not_called()
    provider.embed.assert_awaited_once_with((query,))
    limit = options[0] if options else 5
    reader.search.assert_awaited_once_with(_float32(VECTOR), EXPECTED, limit)
    assert reader.search.await_args.args[1] is EXPECTED


@pytest.mark.parametrize("limit", [None, 1, 32])
def test_hybrid_raw_query_and_unmodified_results(deps, limit):
    provider, reader = deps
    hits = () if limit == 1 else (HybridHit(HITS[0], 1 / 61, None, 1),)
    reader.search.return_value = hits
    provider.get_identity.return_value = replace(EXPECTED)
    query = " \tECG & 'β' ".ljust(4095) + "\n"
    service = RegistryHybridQuery(*deps, EXPECTED)
    options = {} if limit is None else {"limit": limit}
    assert asyncio.run(service.search_text(query, **options)) is hits
    assert provider.get_identity.call_count == 2
    provider.initialize.assert_not_called()
    provider.embed.assert_awaited_once_with((query,))
    reader.search.assert_awaited_once_with(
        query, _float32(VECTOR), EXPECTED, limit or 5
    )
    assert reader.search.await_args.args[2] is EXPECTED


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize(
    "actual",
    INVALID
    + [
        replace(EXPECTED, provider="other"),
        replace(EXPECTED, model_name="other"),
        replace(EXPECTED, model_sha256="f" * 64),
        ProviderError("not initialized"),
    ],
)
def test_rejected_identity(query_type, deps, actual, after):
    provider, reader = deps
    provider.get_identity.side_effect = [EXPECTED, actual] if after else [actual]
    with pytest.raises(ProviderError):
        asyncio.run(query_type(*deps, EXPECTED).search_text("x"))
    assert provider.embed.await_count == int(after)
    reader.search.assert_not_called()


@pytest.mark.parametrize(
    "response",
    [
        None,
        [],
        [VECTOR, VECTOR],
        [None],
        [bytes([1]) * 768],
        [[1] * 767],
        [[1] * 769],
        [[True] * 768],
        [[0] * 768],
        [[1e-60] * 768],
        [[1e50] * 768],
        [[float("inf")] * 768],
        [[float("nan")] * 768],
    ],
)
def test_bad_response(query_type, deps, response):
    provider, reader = deps
    provider.embed.return_value = response
    with pytest.raises(ProviderError):
        asyncio.run(query_type(*deps, EXPECTED).search_text("x"))
    provider.embed.assert_awaited_once()
    reader.search.assert_not_called()


@pytest.mark.parametrize(
    "stage,error",
    [
        ("embed", ProviderError()),
        ("embed", TransientProviderError()),
        ("embed", TimeoutError()),
        ("embed", RuntimeError()),
        ("search", OperationalError("read", {}, Exception())),
        ("search", TimeoutError()),
    ],
)
def test_failure_propagates(query_type, deps, stage, error):
    provider, reader = deps
    operation = provider.embed if stage == "embed" else reader.search
    operation.side_effect = error
    with pytest.raises(type(error)) as caught:
        asyncio.run(query_type(*deps, EXPECTED).search_text("x"))
    assert caught.value is error
    provider.embed.assert_awaited_once()
    assert reader.search.await_count == int(stage == "search")


@pytest.mark.parametrize("stage", ["embed", "search"])
@pytest.mark.parametrize("trigger", ["caller", "deadline", "both"])
@pytest.mark.parametrize("outcome", ["propagate", "return", "translate"])
def test_cancellation_precedence(query_type, deps, stage, trigger, outcome):
    provider, reader = deps
    entered = asyncio.Event()

    async def block(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if trigger == "both":
                asyncio.current_task().cancel("caller")
            if outcome == "propagate":
                raise
            if outcome == "translate":
                raise TransientProviderError() if stage == "embed" else RuntimeError()
            return [VECTOR] if stage == "embed" else HITS

    async def exercise():
        operation = provider.embed if stage == "embed" else reader.search
        operation.side_effect = block
        timeout = 60 if trigger == "caller" else 0.02
        service = query_type(*deps, EXPECTED, request_timeout=timeout)
        async with asyncio.timeout(2):
            task = asyncio.create_task(service.search_text("x"))
            await entered.wait()
            if trigger == "caller":
                task.cancel("caller")
            expected = TimeoutError if trigger == "deadline" else asyncio.CancelledError
            with pytest.raises(expected):
                await task

    asyncio.run(exercise())
    provider.embed.assert_awaited_once()
    assert reader.search.await_count == int(stage == "search")


@pytest.mark.parametrize("stage", ["embed", "search"])
@pytest.mark.parametrize("fail", [False, True])
def test_single_absolute_deadline_before_timer_fires(
    query_type, deps, stage, fail, monkeypatch
):
    provider, reader = deps

    async def exercise():
        loop = asyncio.get_running_loop()
        start = loop.time()
        clock = Mock(return_value=start)
        monkeypatch.setattr(loop, "time", clock)

        def late():
            clock.return_value = start + 60
            if fail:
                raise RuntimeError("late failure")

        async def embed(texts):
            if stage == "embed":
                late()
            else:
                clock.return_value = start + 40
            return [VECTOR]

        async def search(*args):
            late()
            return HITS

        provider.embed.side_effect = embed
        reader.search.side_effect = search
        with pytest.raises(TimeoutError):
            await query_type(*deps, EXPECTED).search_text("x")

    asyncio.run(exercise())
    provider.embed.assert_awaited_once()
    assert reader.search.await_count == int(stage == "search")
