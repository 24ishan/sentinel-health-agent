"""Offline generation contract, wire guard and answer scoring tests."""

import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest
from ollama import AsyncClient

from app.vector_db.ollama_evidence_generator import (
    DIGEST,
    MODEL,
    OllamaEvidenceGenerator,
)
from app.vector_db.registry_answer import EvidenceValidationError, RegistryAnswer
from tests import answer_evaluation as bench

BASE = "http://synthetic.invalid:11434"
ABSTAIN = '{"status":"abstain","evidence":[]}'


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)


def answer(*pairs):
    return json.dumps(
        {
            "status": "answer",
            "evidence": [{"source_id": k, "quote": q} for k, q in pairs],
        }
    )


def test_frozen():
    bench.validate()
    assert bench.fingerprint() == (
        "12d1248bd6ec0ef9df02c9fab7dfae5ddc65dee5d742ca14aee3a3b0c940c7b2"
    )
    assert sum(map(len, bench.REQUIRED.values())) == 21
    assert [k for k, v in bench.REQUIRED.items() if not v] == ["Q16", "Q17", "Q18"]


def test_drift(monkeypatch):
    monkeypatch.setitem(bench.REQUIRED, "Q16", (bench.BADGES,))
    with pytest.raises(ValueError):
        bench.RequestGuard(BASE)


def test_scoring():
    responses = [ABSTAIN] * 18
    responses[0] = answer(bench.BADGES)
    responses[1] = answer(bench.BADGES)
    responses[2] = answer(("E3", "Aster"))
    responses[3] = answer(("E4", "CSV"))
    responses[4] = answer(bench.BINDER, bench.BADGES)
    responses[5] = answer(("E6", "invented"))
    responses[13] = answer(bench.BINDER, bench.BATTERIES)
    responses[14] = answer(bench.BADGES)
    responses[16] = answer(bench.BINDER)
    responses[17] = "broken"
    report = asyncio.run(bench.evaluate(AsyncMock(side_effect=responses)))
    assert report["answerable"] == {
        "complete": 2,
        "incomplete": 5,
        "invalid": 1,
        "false_abstention": 7,
    }
    assert report["unsupported"] == {
        "correct_abstention": 1,
        "unsupported_answer": 1,
        "invalid": 1,
    }
    assert report["verified_citations"] == 10
    assert report["correct_source_citations"] == 7
    assert report["coverage"] == 6 / 21
    assert report["questions"]["Q15"]["missing"] == [bench.CARDS]
    assert report["questions"]["Q3"]["citations"][0]["source_correct"]


def test_bad_provenance_aborts():
    generator = AsyncMock(return_value=answer(bench.BADGES))
    service = RegistryAnswer(bench.FixedSearch(), generator)
    result = asyncio.run(service.answer("x"))
    forged = replace(result.evidence[0], page_number=2)
    with pytest.raises(RuntimeError, match="provenance"):
        bench.score("Q1", replace(result, evidence=(forged,)))


def client_for(handler, **options):
    settings = dict(timeout=10, trust_env=False, follow_redirects=False)
    return AsyncClient(
        host=BASE, transport=httpx.MockTransport(handler), **(settings | options)
    )


def catalog(digest=DIGEST):
    return httpx.Response(200, json={"models": [{"model": MODEL, "digest": digest}]})


def chat(content=ABSTAIN, **overrides):
    body = {
        "model": MODEL,
        "message": {"role": "assistant", "content": content},
        "done": True,
        "done_reason": "stop",
    }
    return httpx.Response(200, json=body | overrides)


def test_real_client_mock_transport_only():
    guard = bench.RequestGuard(BASE)
    calls = []

    def handle(request):
        calls.append(request.method)
        if request.method == "GET":
            return catalog()
        body = json.loads(request.content)
        assert body["tools"] == [] and body["stream"] is False
        assert body["format"]["additionalProperties"] is False
        system, user = body["messages"]
        assert system["role"] == "system" and user["role"] == "user"
        data = json.loads(user["content"])
        assert data["question"] == bench.ev.QUESTIONS[guard.posts - 1].text
        assert [s["content"] for s in data["sources"]] == [
            t for _, t in bench.ev.DOCUMENTS
        ]
        if guard.posts == 1:
            return chat(done_reason="length")
        if guard.posts == 2:
            return chat("bad JSON")
        return chat()

    async def exercise():
        client = client_for(handle, event_hooks={"request": [guard]})
        async with client._client:
            generator = OllamaEvidenceGenerator(client)
            with pytest.raises(RuntimeError, match="initialization"):
                await generator("system", "user")
            await generator.initialize()
            report = await bench.evaluate(generator)
            assert report["answerable"]["invalid"] == 2
            assert not client._client.is_closed
        assert client._client.is_closed
        assert (guard.posts, guard.gets) == (18, 37)
        for method, url in [("GET", guard.tags), ("POST", guard.chat)]:
            with pytest.raises(RuntimeError):
                await guard(httpx.Request(method, url))

    asyncio.run(exercise())
    assert calls == ["GET"] + ["GET", "POST", "GET"] * 18


@pytest.mark.parametrize("at", [1, 2, 3])
def test_digest_failure_stops(at):
    calls = []

    def handle(request):
        calls.append(request.method)
        if request.method == "POST":
            return chat()
        return catalog("a" * 64 if calls.count("GET") == at else DIGEST)

    async def exercise():
        client = client_for(handle)
        async with client._client:
            generator = OllamaEvidenceGenerator(client)
            with pytest.raises(RuntimeError, match="generation model"):
                await generator.initialize()
                await bench.evaluate(generator)
            with pytest.raises(RuntimeError, match="initialization"):
                await generator("s", "u")

    asyncio.run(exercise())
    assert calls.count("GET") == at
    assert calls.count("POST") == int(at == 3)


@pytest.mark.parametrize(
    "options",
    [
        {"timeout": None},
        {"timeout": float("inf")},
        {"trust_env": True},
        {"follow_redirects": True},
        {"headers": {"Authorization": "test"}},
    ],
)
def test_unsafe_client(options):
    async def exercise():
        client = client_for(lambda request: pytest.fail("request"), **options)
        async with client._client:
            with pytest.raises(ValueError):
                OllamaEvidenceGenerator(client)

    asyncio.run(exercise())


@pytest.mark.parametrize("error", [TimeoutError(), asyncio.CancelledError()])
def test_operational_failure_aborts(error):
    generator = AsyncMock(side_effect=error)
    with pytest.raises(type(error)):
        asyncio.run(bench.evaluate(generator))
    generator.assert_awaited_once()


@pytest.mark.parametrize("change", ["model", "messages", "format", "tools", "options"])
def test_reject_changed_request(change):
    guard = bench.RequestGuard(BASE)
    for _ in range(2):
        asyncio.run(guard(httpx.Request("GET", guard.tags)))
    body = bench.payloads()[0]
    body[change] = "changed"
    with pytest.raises(RuntimeError):
        asyncio.run(guard(httpx.Request("POST", guard.chat, json=body)))
    assert guard.posts == 0


@pytest.mark.parametrize("suffix", ["/path", "?key=1", "#bad"])
def test_endpoint(suffix):
    with pytest.raises(ValueError):
        bench.RequestGuard(BASE + suffix)


def test_wrong_host_credentials_and_order():
    guard = bench.RequestGuard(BASE)
    for request in [
        httpx.Request("GET", "http://other.invalid:11434/api/tags"),
        httpx.Request("GET", guard.tags, headers={"Cookie": "test"}),
        httpx.Request("POST", guard.chat),
    ]:
        with pytest.raises(RuntimeError):
            asyncio.run(guard(request))
    assert guard.gets == guard.posts == 0


@pytest.mark.parametrize(
    "message",
    [
        {"role": "user", "content": ABSTAIN},
        {"role": "assistant", "content": ABSTAIN, "tool_name": "unexpected"},
        {
            "role": "assistant",
            "content": ABSTAIN,
            "tool_calls": [{"function": {"name": "x", "arguments": {}}}],
        },
    ],
)
def test_unexpected_message_is_invalid(message):
    def handle(request):
        return catalog() if request.method == "GET" else chat(message=message)

    async def exercise():
        client = client_for(handle)
        async with client._client:
            generator = OllamaEvidenceGenerator(client)
            await generator.initialize()
            with pytest.raises(EvidenceValidationError):
                await generator("instructions", "data")

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["timeout", "model"])
def test_wire_failure_consumes_budget_and_stops(failure):
    guard = bench.RequestGuard(BASE)

    def handle(request):
        if request.method == "GET":
            return catalog()
        assert guard.posts == 1
        if failure == "timeout":
            raise httpx.ReadTimeout("synthetic")
        return chat(model="other")

    async def exercise():
        client = client_for(handle, event_hooks={"request": [guard]})
        async with client._client:
            generator = OllamaEvidenceGenerator(client)
            await generator.initialize()
            expected = httpx.ReadTimeout if failure == "timeout" else RuntimeError
            with pytest.raises(expected):
                await bench.evaluate(generator)
            assert guard.posts == 1
            assert guard.gets == (2 if failure == "timeout" else 3)

    asyncio.run(exercise())
