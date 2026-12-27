"""Closed protocol rehearsals only, using synthetic data and HTTPX MockTransport."""

import asyncio
import json
from collections import Counter

import httpx
import pytest

from app.backend.public_cache.catalog import Candidate
from tests import cache_benchmark as b
from tests.integration import cache_controlled_probe as probe

ORIGIN = "http://127.0.0.1:11434"
ENV = {
    "PYTHON_DOTENV_DISABLED": "1",
    "SENTINEL_TEST_PG17": "1",
    "SENTINEL_TEST_KAFKA": "0",
    "SENTINEL_TEST_INTEGRATED_DEMO": "0",
    "SENTINEL_TEST_MCP_STDIO": "0",
    "SENTINEL_TEST_CACHE_MODELS": "1",
    "SENTINEL_TEST_CACHE_PG": "0",
    "SENTINEL_PROBE_ENDPOINT": ORIGIN,
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)


def test_exclusive_gates_and_manifest(monkeypatch):
    pg = dict(ENV, SENTINEL_TEST_CACHE_MODELS="0", SENTINEL_TEST_CACHE_PG="1")
    for mode, env in [("PG", pg), ("MODELS", ENV)]:
        assert b.enabled(env, mode) and not b.enabled({}, mode)
        for key in env.keys() - {"SENTINEL_PROBE_ENDPOINT"}:
            assert not b.enabled(env | {key: "1" if env[key] == "0" else "0"}, mode)
    assert b.approved_endpoint(ENV) == ORIGIN
    for invalid in [
        pg,
        dict(ENV, OLLAMA_HOST=ORIGIN),
        dict(ENV, OLLAMA_API_KEY="synthetic"),
    ]:
        with pytest.raises(ValueError):
            b.approved_endpoint(invalid)
    assert b.fingerprint() == b.FROZEN
    with monkeypatch.context() as changed:
        changed.setattr(b, "ANSWERS", (b.Article.OPEN.value,))
        with pytest.raises(ValueError, match="Changed benchmark manifest"):
            b.Guard(ORIGIN)
    assert len(b.SCHEDULE) == 17
    for arm in "AB":
        assert tuple(q for a, q in b.SCHEDULE if a == arm) == tuple(b.Question) * 2
    monkeypatch.setattr(b, "THRESHOLD", 0.94)
    with pytest.raises(ValueError):
        b.Guard(ORIGIN)


@pytest.mark.parametrize(
    "endpoint",
    [
        "",
        ORIGIN + "/",
        ORIGIN + "?x",
        "http://example.org:11434",
        "http://8.8.8.8:11434",
        "http://169.254.169.254:11434",
        "http://user@127.0.0.1:11434",
    ],
)
def test_refuse_other_destinations(endpoint):
    with pytest.raises(ValueError):
        b.approved_endpoint(dict(ENV, SENTINEL_PROBE_ENDPOINT=endpoint))


@pytest.mark.parametrize(
    "change",
    [
        "origin",
        "path",
        "auth",
        "cookie",
        "duplicate",
        "question",
        "model",
        "extra",
        "order",
    ],
)
def test_guard_fails_closed(change):
    async def run():
        guard = b.Guard(ORIGIN)
        tags = httpx.Request("GET", ORIGIN + "/api/tags")
        await guard(tags)
        await guard(tags)
        guard.start()
        await guard(tags)
        body = b.payload("embed", b.Question.OPEN)
        if change == "question":
            body = b.payload("embed", b.Question.HIDE)
        if change == "model":
            body["model"] = "other"
        if change == "extra":
            body["options"] = {}
        content = json.dumps(body)
        if change == "duplicate":
            content = '{"truncate":false,' + content[1:]
        url = ("http://127.0.0.2:11434" if change == "origin" else ORIGIN) + (
            "/api/pull" if change == "path" else "/api/embed"
        )
        headers = {
            "auth": {"Authorization": "synthetic"},
            "cookie": {"Cookie": "synthetic"},
        }.get(change, {})
        with pytest.raises(RuntimeError):
            await guard(
                tags
                if change == "order"
                else httpx.Request("POST", url, content=content, headers=headers)
            )
        with pytest.raises(RuntimeError):
            await guard(tags)
        assert guard.counts == dict(tags=3, embed=0, chat=0)

    asyncio.run(run())


class Memory:
    def __init__(self):
        self.rows = {}
        self.calls = Counter()

    async def exact(self, profile, q):
        self.calls["exact"] += 1
        return self.rows.get(q, (None, None))[0]

    async def nearest(self, profile, vector):
        self.calls["nearest"] += 1
        return tuple(
            Candidate(
                entry, 1.0 - sum(x * y for x, y in zip(saved, vector, strict=True))
            )
            for entry, saved in self.rows.values()
        )

    async def put(self, profile, entry, vector):
        self.calls["put"] += 1
        self.rows[entry.question] = (entry, vector)


class Script:
    def __init__(self, case):
        self.case = case
        self.calls = Counter()
        self.chats = []

    def __call__(self, request):
        kind = request.url.path.split("/")[-1]
        self.calls[kind] += 1
        if kind == "tags":
            if self.case == "redirect":
                return httpx.Response(307, headers={"location": ORIGIN + "/api/pull"})
            digest = (
                "f" * 64 if self.case == "drift" and self.calls[kind] == 6 else b.DIGEST
            )
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"model": b.MODEL, "digest": digest},
                        {
                            "model": b.EXPECTED.model_name,
                            "digest": b.EXPECTED.model_sha256,
                        },
                    ]
                },
            )
        data = json.loads(request.content)
        if kind == "embed":
            if self.case == "timeout" and self.calls[kind] == 2:
                raise httpx.ReadTimeout("synthetic-error")
            q = b.Question(data["input"][0])
            vector = [0.0] * 768
            index = (
                list(b.Question).index(q)
                if self.case == "distinct"
                else list(b.Article).index(b.APPROVED[q])
            )
            vector[index] = 1.0
            return httpx.Response(
                200,
                json={
                    "model": data["model"],
                    "embeddings": [vector],
                    "prompt_eval_count": 4,
                },
            )
        self.chats.append(data)
        q = b.Question(data["messages"][1]["content"])
        answer = b.APPROVED[q]
        if self.case == "opposite" or (
            self.case == "partial" and self.calls[kind] == 2
        ):
            answer = next(article for article in b.Article if article is not answer)
        content = json.dumps({"answer": answer.value})
        if self.case == "malformed":
            content = '{"answer":"synthetic-invalid-output"'
        if self.case == "outside_enum":
            content = json.dumps({"answer": "synthetic-invalid-output"})
        response = {
            "model": data["model"],
            "done": True,
            "done_reason": "stop",
            "message": {"role": "assistant", "content": content},
            "prompt_eval_count": 10,
            "total_duration": 125000000,
        }
        if self.case != "partial" or self.calls[kind] != 2:
            response["eval_count"] = 0
        return httpx.Response(200, json=response)


def rehearse(case="matched"):
    store = Memory()
    script = Script(case)
    report = {}
    asyncio.run(b.measure(store, report, transport=httpx.MockTransport(script)))
    assert report["wire"] == script.calls
    assert report["client_closed"] and report["gateways_drained"]
    assert report["warmup"]["valid"] == (case in ("matched", "partial", "distinct"))
    assert [(r["arm"], r["variant"]) for r in report["rows"]] == [
        (a, q.name) for a, q in b.SCHEDULE[1:]
    ]
    serialized = json.dumps(report, allow_nan=False)
    for forbidden in [
        b.INSTRUCTIONS,
        b.Article.OPEN.value,
        b.Question.OPEN.value,
        "synthetic-invalid-output",
        ORIGIN,
    ]:
        assert forbidden not in serialized
    assert report["local_operating_cost"] is None and not report["paid_api_used"]
    return report, store


def test_arms_and_usage():
    report, store = rehearse()
    assert report["outputs_valid"]
    assert store.calls == dict(exact=8, nearest=6, put=2)
    assert report["wire"] == dict(embed=7, chat=11, tags=38)
    a, optimized = report["A"], report["B"]
    assert a["requests"] == a["valid"] == optimized["valid"] == 8
    assert a["embedding"]["attempts"] == 0 and "cache" not in a
    assert a["generation"]["input"]["complete_total"] == 80
    assert optimized["generation"]["attempts"] == 2
    assert optimized["embedding"]["input"]["complete_total"] == 24
    assert optimized["embedding"]["output"]["coverage"] == {"not_applicable": 6}
    cache = optimized["cache"]
    assert cache["decisions"] == dict(
        exact=2, semantic=4, miss=2, bypass=0, incomplete=0
    )
    assert (
        cache["eligible"] == 8
        and cache["avoided"] == cache["hits"] == 6
        and cache["hit_rate"] == 6 / 8
    )
    assert report["comparison"]["generation_attempts_B_minus_A"] == -6
    for row in report["rows"]:
        if row["arm"] == "A":
            assert row["decision"] is row["lookup_s"] is row["embedding"] is None
            assert row["generation"]["provider_s"] == 0.125
        elif row["decision"] in ("exact", "semantic"):
            assert row["generation"] is None
            assert (row["embedding"] is None) == (row["decision"] == "exact")


def test_no_semantic_hit_assumption():
    report, _ = rehearse("distinct")
    assert report["B"]["cache"]["decisions"] == dict(
        exact=4, semantic=0, miss=4, bypass=0, incomplete=0
    )


def test_same_constrained_chat_in_warmup_and_both_arms():
    # Force generation in every slot by choosing the other schema-valid answer.
    script = Script("opposite")
    report = {}
    asyncio.run(b.measure(Memory(), report, transport=httpx.MockTransport(script)))
    expected = {
        "type": "object",
        "properties": {
            "answer": {
                "type": "string",
                "enum": [b.Article.OPEN.value, b.Article.CLOSE.value],
            }
        },
        "required": ["answer"],
        "additionalProperties": False,
    }
    by_question = {}
    for (_, q), body in zip(b.SCHEDULE, script.chats, strict=True):
        assert body["format"] == expected
        assert body["messages"][1] == {"role": "user", "content": q.value}
        assert body == by_question.setdefault(q, body)
    assert set(by_question) == set(b.Question)


@pytest.mark.parametrize("article", list(b.Article))
def test_exact_extraction(article):
    assert b.parse_answer(json.dumps({"answer": article.value})) == article.value


@pytest.mark.parametrize(
    "content",
    [
        b.Article.OPEN.value,
        '{"answer":',
        "{}",
        "[]",
        "null",
        '{"answer":false}',
        '{"answer":null}',
        '{"answer":"synthetic-invalid-output"}',
        json.dumps({"answer": b.Article.OPEN.value + " "}),
        json.dumps({"answer": b.Article.OPEN.value, "extra": None}),
        '{"answer":"wrong","answer":' + json.dumps(b.Article.OPEN.value) + "}",
        json.dumps({"answer": b.Article.OPEN.value}) + " trailing",
    ],
)
def test_reject_invalid_json_contract(content):
    with pytest.raises(ValueError, match="^Invalid FAQ ") as error:
        b.parse_answer(content)
    assert content not in str(error.value)


@pytest.mark.parametrize(
    "case,attempt_outcome",
    [("opposite", "success"), ("malformed", "failure"), ("outside_enum", "failure")],
)
def test_invalid_outputs_reach_schedule_limit_without_publication(
    case, attempt_outcome
):
    report, store = rehearse(case)
    assert not report["outputs_valid"]
    assert all(
        r["outcome"] == "failure" and r["generation"]["outcome"] == attempt_outcome
        for r in report["rows"]
    )
    assert store.calls["put"] == 0
    assert report["B"]["generation"]["input"]["complete_total"] == 80
    assert not store.rows and report["A"]["failed"] == report["B"]["failed"] == 8
    assert report["B"]["cache"]["avoided"] == 0
    assert report["wire"] == dict(chat=17, embed=9, tags=54)
    assert report["responses"] == {"200": 80}
    guard = b.Guard(ORIGIN)
    guard.index = len(b.SCHEDULE) - 1
    guard.phase = "idle"
    with pytest.raises(RuntimeError):
        guard.start()


def test_partial_usage_and_latency_statistics():
    report, _ = rehearse("partial")
    rows = [r for r in report["rows"] if r["arm"] == "A"]
    for r, duration in zip(rows, [8, 3, 4, 7, 2, 1, 5, 6], strict=True):
        r["elapsed_s"] = duration
    summary = b.summarize(rows)
    assert summary["latency_s"] == dict(min=1, median=4.5, max=8)
    assert summary["failed"] == 1 and summary["generation"]["attempts"] == 8
    assert summary["generation"]["output"] == dict(
        coverage={"unavailable": 1, "reported": 7},
        reported_subtotal=0,
        complete_total=None,
    )
    assert summary["embedding"]["input"]["reported_subtotal"] is None


@pytest.mark.parametrize("case", ["drift", "timeout", "redirect"])
def test_abort_and_close(case):
    report = {}
    script = Script(case)
    with pytest.raises(RuntimeError):
        asyncio.run(b.measure(Memory(), report, transport=httpx.MockTransport(script)))
    assert report["client_closed"] and "comparison" not in report
    assert script.calls["chat"] == {"redirect": 0, "drift": 1, "timeout": 2}[case]
    assert "synthetic-error" not in json.dumps(report)


def test_cleanup_failure(monkeypatch):
    async def fail(self):
        raise RuntimeError("synthetic-close-error")

    monkeypatch.setattr(httpx.MockTransport, "aclose", fail)
    report = {}
    with pytest.raises(RuntimeError, match="synthetic-close-error"):
        asyncio.run(
            b.measure(
                Memory(), report, transport=httpx.MockTransport(Script("matched"))
            )
        )
    assert report["gateways_drained"] and not report["client_closed"]
    assert "synthetic-close-error" not in json.dumps(report)


def test_scripted_database_scenario_without_server():
    store = Memory()
    asyncio.run(probe.scripted(store, b.PROFILE))
    assert set(store.rows) == {b.Question.OPEN, b.Question.CLOSE, b.Question.SHOW}


def test_controlled_entry_points_stop_before_setup(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        b, "AsyncClient", lambda **kw: pytest.fail("client constructed")
    )
    monkeypatch.setattr(probe.pg, "docker", lambda *a: pytest.fail("Docker invoked"))
    request = SimpleNamespace(session=SimpleNamespace(testscollected=1))
    # Force missing dedicated authorization even in a misconfigured unit environment.
    monkeypatch.setattr(b, "os", SimpleNamespace(environ={}))
    monkeypatch.setattr(probe, "os", b.os)
    for mode in ("PG", "MODELS"):
        with pytest.raises(pytest.skip.Exception):
            probe.run(request, mode)
    with pytest.raises(ValueError):
        asyncio.run(b.measure(Memory(), {}))


def test_db_cleanup_failure_is_not_success(monkeypatch):
    from types import SimpleNamespace

    async def provision(*args):
        raise ValueError("synthetic-provision-error")

    async def dispose():
        raise RuntimeError("synthetic-disposal-error")

    engine = SimpleNamespace(
        pool=SimpleNamespace(checkedout=lambda: 0), dispose=dispose
    )
    server = SimpleNamespace(engine=lambda db: engine, user="synthetic")
    monkeypatch.setattr(probe, "provision", provision)
    report = {}
    with pytest.raises(RuntimeError, match="synthetic-disposal-error"):
        asyncio.run(probe.exercise(server, "synthetic", "PG", report))
    assert "engine_disposed" not in report and "pool_returned" not in report
