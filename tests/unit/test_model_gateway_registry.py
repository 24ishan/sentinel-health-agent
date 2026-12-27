"""Offline integration at the existing Ollama SDK response boundary."""

import asyncio
import json
from dataclasses import asdict

import httpx
import pytest
from ollama import AsyncClient

from app.backend.model_gateway.accounting import Count, Outcome, Source
from app.backend.model_gateway.contracts import Model
from app.backend.model_gateway.execution import Gateway, Policy
from app.backend.model_gateway.registry import embeddings, evidence
from app.vector_db.ollama_embedding_provider import OllamaEmbeddingProvider
from app.vector_db.ollama_evidence_generator import (
    DIGEST,
    MODEL,
    OllamaEvidenceGenerator,
)
from app.vector_db.registry_ingestion import EmbeddingIdentity, ProviderError

IDENTITY = EmbeddingIdentity("ollama", "nomic-embed-text:latest", "a" * 64, 768)
SECRET = "synthetic-private-content"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)


def client_for(handler):
    return AsyncClient(
        host="http://synthetic.invalid",
        timeout=5,
        trust_env=False,
        follow_redirects=False,
        transport=httpx.MockTransport(handler),
    )


def end():
    return asyncio.get_running_loop().time() + 3


def catalog(name=IDENTITY.model_name, digest=IDENTITY.model_sha256):
    return httpx.Response(200, json={"models": [{"model": name, "digest": digest}]})


def test_embedding_wire_usage_and_ownership():
    calls = []
    vectors = [[0.123456789] * 768, [0.75] * 768]

    def handle(request):
        calls.append(request.url.path)
        if request.method == "GET":
            return catalog()
        assert json.loads(request.content) == {
            "model": IDENTITY.model_name,
            "input": [SECRET, "second"],
            "truncate": False,
        }
        return httpx.Response(
            200,
            json={
                "model": IDENTITY.model_name,
                "embeddings": vectors,
                "prompt_eval_count": 7,
                "eval_count": 2,
                "total_duration": 125000000,
            },
        )

    async def run():
        client = client_for(handle)
        async with client._client:
            provider = OllamaEmbeddingProvider(client, IDENTITY)
            with pytest.raises(ProviderError):
                embeddings(provider)
            await provider.initialize()
            route = embeddings(provider)
            assert (route.dimension, route.digest) == (768, "a" * 64)
            gateway = Gateway(route)
            result = await gateway.run((SECRET, "second"), deadline=end())
            assert result.value == vectors
            assert result.record.embedding_items == 2
            (attempt,) = result.record.attempts
            assert attempt.effective is Model.NOMIC
            assert attempt.dispatched is True
            assert attempt.provider_seconds == 0.125
            assert attempt.input_tokens == Count(Source.REPORTED, 7)
            assert attempt.output_tokens == Count(Source.NA)
            assert str(vectors[0][0]) not in repr(result)
            assert SECRET not in repr(asdict(result.record))
            await gateway.aclose()
            assert not client._client.is_closed
        assert client._client.is_closed

    asyncio.run(run())
    assert calls == ["/api/tags", "/api/tags", "/api/embed", "/api/tags"]


@pytest.mark.parametrize(
    "phase", ["before", "after", "response", "invalid", "transport"]
)
def test_embedding_rejection_and_dispatch(phase):
    calls = []

    def handle(request):
        calls.append(request.method)
        if request.method == "GET":
            if (phase == "before" and len(calls) == 2) or (
                phase == "after" and len(calls) == 4
            ):
                return catalog(digest="b" * 64)
            return catalog()
        if phase == "transport":
            raise httpx.ReadTimeout(SECRET)
        return httpx.Response(
            200,
            json={
                "model": "other" if phase == "response" else IDENTITY.model_name,
                "embeddings": [[1.0] * (1 if phase == "invalid" else 768)],
                "prompt_eval_count": 5,
            },
        )

    async def run():
        client = client_for(handle)
        async with client._client:
            adapter = OllamaEmbeddingProvider(client, IDENTITY)
            await adapter.initialize()
            gateway = Gateway(embeddings(adapter), Policy(primary_attempts=2))
            result = await gateway.run((SECRET,), deadline=end())
            (attempt,) = result.record.attempts
            assert result.value is None and SECRET not in repr(result)
            assert attempt.outcome is (
                Outcome.TIMEOUT if phase == "transport" else Outcome.FAILURE
            )
            assert attempt.dispatched is {"before": False, "transport": None}.get(
                phase, True
            )
            assert attempt.effective is (Model.NOMIC if phase == "invalid" else None)
            assert attempt.input_tokens.value == (5 if attempt.dispatched else None)
            if phase in ("before", "after", "response"):
                with pytest.raises(ProviderError):
                    _ = adapter.identity

    asyncio.run(run())
    assert calls.count("POST") == int(phase != "before")


@pytest.mark.parametrize(
    "phase", ["ok", "missing", "negative", "invalid", "transport", "model"]
)
def test_evidence_usage_and_validation(phase):
    calls = []

    def handle(request):
        calls.append(request.method)
        if request.method == "GET":
            return catalog(MODEL, DIGEST)
        body = json.loads(request.content)
        assert body["stream"] is False
        assert [m["role"] for m in body["messages"]] == ["system", "user"]
        if phase == "transport":
            raise httpx.ReadTimeout(SECRET)
        response = {
            "model": "other" if phase == "model" else MODEL,
            "done": True,
            "done_reason": "length" if phase == "invalid" else "stop",
            "message": {"role": "assistant", "content": SECRET},
        }
        if phase != "missing":
            response.update(
                prompt_eval_count=0,
                eval_count=-1 if phase == "negative" else 4,
                total_duration=-1 if phase == "negative" else 1000000,
            )
        return httpx.Response(200, json=response)

    async def run():
        client = client_for(handle)
        async with client._client:
            generator = OllamaEvidenceGenerator(client)
            await generator.initialize()
            gateway = Gateway(evidence(generator))
            result = await gateway.run(("instructions", SECRET), deadline=end())
            assert SECRET not in repr(result)
            (attempt,) = result.record.attempts
            if phase == "transport":
                assert attempt.dispatched is None
                assert attempt.outcome is Outcome.TIMEOUT
                return
            assert attempt.dispatched is True
            assert attempt.effective is (None if phase == "model" else Model.LLAMA)
            if phase in ("invalid", "model"):
                assert result.value is None
                assert attempt.outcome is Outcome.FAILURE
            else:
                assert result.value == SECRET
                assert result.record.outcome is Outcome.SUCCESS
            assert attempt.input_tokens.value == (None if phase == "missing" else 0)
            if phase in ("missing", "negative"):
                assert attempt.output_tokens == Count()
                assert attempt.provider_seconds is None
            else:
                assert attempt.output_tokens == Count(Source.REPORTED, 4)
                assert attempt.provider_seconds == 0.001

    asyncio.run(run())
    assert calls.count("GET") == (2 if phase == "transport" else 3)
    assert calls.count("POST") == 1


def test_suppressed_catalog_cancellation_cannot_start_inference_or_share_adapter():
    async def run():
        gate = asyncio.Event()
        calls = []

        async def handle(request):
            calls.append(request.method)
            if len(calls) == 2:
                try:
                    await gate.wait()
                except asyncio.CancelledError:
                    await gate.wait()
            return catalog()

        client = client_for(handle)
        async with client._client:
            provider = OllamaEmbeddingProvider(client, IDENTITY)
            await provider.initialize()
            gateway = Gateway(embeddings(provider), Policy(attempt_seconds=0.02))
            other = Gateway(embeddings(provider))
            result = await gateway.run(("one",), deadline=end())
            assert result.record.outcome is Outcome.TIMEOUT
            assert result.record.attempts[0].dispatched is False
            blocked = await other.run(("two",), deadline=end())
            assert blocked.record.outcome is Outcome.FAILURE
            gate.set()
            await gateway.aclose()
            assert calls == ["GET", "GET"]

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("bad", [None, True, -1, "7", 1.25])
def test_invalid_sdk_metadata_is_unavailable(bad):
    from types import SimpleNamespace

    from app.backend.model_gateway.execution import Observation
    from app.backend.model_gateway.registry import _Observer

    async def run():
        obs = Observation(end())
        observer = _Observer(obs, Model.LLAMA)
        observer.begin()
        observer.received(
            SimpleNamespace(prompt_eval_count=bad, eval_count=bad, total_duration=bad)
        )
        assert obs.input_tokens == obs.output_tokens == Count()
        assert obs.provider_seconds is None

    asyncio.run(run())


@pytest.mark.parametrize("after_response", [True, False])
def test_embedding_retry_only_before_response(after_response):
    calls = []

    def handle(request):
        calls.append(request.method)
        if len(calls) == (4 if after_response else 2):
            return httpx.Response(503, json={"error": SECRET})
        if request.method == "GET":
            return catalog()
        return httpx.Response(
            200, json={"model": IDENTITY.model_name, "embeddings": [[0.25] * 768]}
        )

    async def run():
        client = client_for(handle)
        async with client._client:
            provider = OllamaEmbeddingProvider(client, IDENTITY)
            await provider.initialize()
            gateway = Gateway(
                embeddings(provider), Policy(primary_attempts=2, retry_seconds=0.001)
            )
            result = await gateway.run(("one",), deadline=end())
            assert SECRET not in repr(result)
            assert calls.count("POST") == 1
            if after_response:
                assert result.record.outcome is Outcome.FAILURE
                assert len(result.record.attempts) == 1
                assert result.record.attempts[0].effective is None
            else:
                assert result.record.outcome is Outcome.SUCCESS
                assert [a.dispatched for a in result.record.attempts] == [False, True]

    asyncio.run(run())
