"""Offline only. Exercise the guards and paired loop without importing the probe."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
from uuid import UUID

import httpx
import pytest

from app.vector_db.registry_hybrid import HybridHit
from app.vector_db.registry_ingestion import ProviderError
from tests import retrieval_evaluation as ev
from tests.retrieval_evaluation_run import RequestGuard, evaluate, opted_in

BASE = "http://synthetic.invalid:11434"
CATALOG = BASE + "/api/tags"
EMBED = BASE + "/api/embed"
FIRST = ev.DOCUMENTS[0][1]


def payload(text):
    return {"model": ev.EXPECTED.model_name, "input": [text], "truncate": False}


def send(guard, method="GET", url=CATALOG, **kwargs):
    asyncio.run(guard(httpx.Request(method, url, **kwargs)))


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://synthetic.invalid:11434",
        "http://synthetic.invalid",
        "http://synthetic.invalid:1234",
        "http://user@synthetic.invalid:11434",
        BASE + "/api",
        BASE + "?q=1",
        BASE + "#fragment",
    ],
)
def test_reject_endpoint(endpoint):
    with pytest.raises(ValueError):
        RequestGuard(endpoint)


def test_both_opt_ins_required():
    pg = {"SENTINEL_TEST_PG17": "1"}
    probe = {"SENTINEL_RETRIEVAL_EVALUATION": "1"}
    assert not opted_in({})
    assert not opted_in(pg)
    assert not opted_in(probe)
    assert opted_in(pg | probe)


def test_manifest_before_requests(monkeypatch):
    monkeypatch.setattr(ev, "MANIFEST_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="benchmark changed"):
        RequestGuard(BASE)


@pytest.mark.parametrize(
    "method,url,options",
    [
        ("POST", EMBED, {"json": payload(FIRST)}),
        ("DELETE", CATALOG, {}),
        ("GET", CATALOG + "?a=1", {}),
        ("GET", BASE + "/api/show", {}),
        ("GET", "http://other.invalid:11434/api/tags", {}),
        ("GET", CATALOG, {"content": b"bad"}),
        ("GET", CATALOG, {"headers": {"Host": "other.invalid"}}),
        ("GET", CATALOG, {"headers": {"Authorization": "x"}}),
        ("GET", CATALOG, {"headers": {"Proxy-Authorization": "x"}}),
        ("GET", CATALOG, {"headers": {"Cookie": "x"}}),
    ],
)
def test_reject_request(method, url, options):
    guard = RequestGuard(BASE)
    with pytest.raises(RuntimeError):
        send(guard, method, url, **options)
    assert guard.posts == guard.reads == 0


@pytest.mark.parametrize(
    "change",
    [
        {"input": [ev.DOCUMENTS[1][1]]},
        {"input": ["search_document: " + FIRST]},
        {"input": [FIRST, FIRST]},
        {"model": "other"},
        {"truncate": True},
        {"truncate": 0},
        {"extra": "x"},
    ],
)
def test_reject_changed_payload(change):
    guard = RequestGuard(BASE)
    send(guard)
    send(guard)
    with pytest.raises(RuntimeError):
        send(guard, "POST", EMBED, json=payload(FIRST) | change)
    assert (guard.posts, guard.reads) == (0, 2)


def test_reject_wrong_post_destination():
    guard = RequestGuard(BASE)
    send(guard)
    send(guard)
    with pytest.raises(RuntimeError):
        send(guard, "POST", BASE + "/api/generate", json=payload(FIRST))
    assert guard.posts == 0


def test_exact_schedule_and_exhaustion():
    guard = RequestGuard(BASE)
    with pytest.raises(RuntimeError):
        guard.verify_complete()
    for batch in ([t for _, t in ev.DOCUMENTS], [q.text for q in ev.QUESTIONS]):
        send(guard)
        for text in batch:
            send(guard)
            send(guard, "POST", EMBED, json=payload(text))
            send(guard)
    guard.verify_complete()
    with pytest.raises(RuntimeError):
        send(guard)
    with pytest.raises(RuntimeError):
        send(guard, "POST", EMBED, json=payload(FIRST))
    assert (guard.posts, guard.reads) == (24, 50)


def test_failed_dispatch_consumes_attempt():
    guard = RequestGuard(BASE)
    send(guard)
    send(guard)

    async def fail(request):
        assert guard.posts == 1
        raise httpx.ReadTimeout("synthetic timeout")

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(fail), event_hooks={"request": [guard]}
        ) as client:
            with pytest.raises(httpx.ReadTimeout):
                await client.post(EMBED, json=payload(FIRST))

    asyncio.run(exercise())
    with pytest.raises(RuntimeError):
        send(guard, "POST", EMBED, json=payload(FIRST))
    assert guard.posts == 1


@pytest.fixture
def deps():
    provider = Mock(identity=ev.EXPECTED, embed=AsyncMock(return_value=[[0.1] * 768]))
    hits = tuple(
        SimpleNamespace(document_id=UUID(int=i), ordinal=0, cosine_distance=i / 10)
        for i in range(1, 7)
    )
    fused = tuple(
        HybridHit(chunk, (2 if i == 1 else 1) / (60 + i), i, 1 if i == 1 else None)
        for i, chunk in enumerate(hits, 1)
    )
    dense = Mock(search=AsyncMock(return_value=hits))
    hybrid = Mock(search=AsyncMock(return_value=fused))
    return provider, dense, hybrid, Mock()


def test_shared_vector_and_report(deps):
    provider, dense, hybrid, verify = deps
    report = asyncio.run(evaluate(*deps))
    assert provider.embed.await_args_list == [call((q.text,)) for q in ev.QUESTIONS]
    assert (
        dense.search.await_count == hybrid.search.await_count == verify.call_count == 18
    )
    assert report["reader_calls"] == {"dense": 18, "hybrid": 18}
    for i, q in enumerate(ev.QUESTIONS):
        vector, identity = dense.search.await_args_list[i].args
        assert vector == (0.10000000149011612,) * 768
        assert identity is ev.EXPECTED
        assert dense.search.await_args_list[i].kwargs == {"limit": 6}
        other = hybrid.search.await_args_list[i]
        assert other == call(q.text, vector, ev.EXPECTED, limit=6)
        assert other.args[1] is vector and other.args[2] is identity
        assert verify.call_args_list[i] == call(dense.search.return_value, vector)
        row = report["rankings"][q.id]
        assert row["dense"] == ev.CORPUS
        assert row["lexical"] == (("D1", 0),)
        assert row["hybrid"][0] == {
            "chunk": ("D1", 0),
            "dense_rank": 1,
            "lexical_rank": 1,
            "cosine_distance": 0.1,
            "fusion_score": 2 / 61,
        }
    assert report["summaries"]["primary"]["paired"]["recall@3"]["tied"] == 9
    assert set(report["unanswerable"]) == {"Q16", "Q17", "Q18"}
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("stage", ["embed", "dense", "verify", "hybrid"])
def test_abort_without_retry(deps, stage):
    provider, dense, hybrid, verify = deps
    operations = [provider.embed, dense.search, verify, hybrid.search]
    index = ["embed", "dense", "verify", "hybrid"].index(stage)
    operations[index].side_effect = RuntimeError("stop")
    with pytest.raises(RuntimeError, match="stop"):
        asyncio.run(evaluate(*deps))
    assert [op.call_count for op in operations] == [int(i <= index) for i in range(4)]


def test_identity_drift(deps):
    provider, dense, hybrid, _ = deps

    async def drift(inputs):
        provider.identity = replace(ev.EXPECTED, model_name="other")
        return [[0.1] * 768]

    provider.embed.side_effect = drift
    with pytest.raises(RuntimeError, match="identity changed"):
        asyncio.run(evaluate(*deps))
    dense.search.assert_not_called()
    hybrid.search.assert_not_called()


def test_malformed_vector(deps):
    provider, dense, hybrid, _ = deps
    provider.embed.return_value = [[0] * 768]
    with pytest.raises(ProviderError):
        asyncio.run(evaluate(*deps))
    dense.search.assert_not_called()
    hybrid.search.assert_not_called()


@pytest.mark.parametrize("field", ["chunk", "fusion_score", "dense_rank", "order"])
def test_reject_inconsistent_hybrid_results(deps, field):
    provider, dense, hybrid, _ = deps
    first, *rest = hybrid.search.return_value
    if field == "order":
        hybrid.search.return_value = (*rest, first)
    else:
        wrong = SimpleNamespace(document_id=UUID(int=1), ordinal=0, cosine_distance=2)
        value = wrong if field == "chunk" else 2
        hybrid.search.return_value = (replace(first, **{field: value}), *rest)
    with pytest.raises(RuntimeError):
        asyncio.run(evaluate(*deps))
    provider.embed.assert_awaited_once()
    dense.search.assert_awaited_once()
    hybrid.search.assert_awaited_once()
