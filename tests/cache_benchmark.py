"""Fixed synthetic postcard protocol. Live transport requires explicit authorization."""

import asyncio
import json
import os
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
from statistics import median

import httpx
from ollama import AsyncClient

from app.backend.model_gateway.accounting import Outcome, Source
from app.backend.model_gateway.contracts import Model
from app.backend.model_gateway.execution import Gateway, Route
from app.backend.model_gateway.registry import _Observer, embeddings
from app.backend.public_cache.catalog import APPROVED, Article, Profile, Question
from app.backend.public_cache.workflow import Decision, PublicFAQ
from app.vector_db.ollama_embedding_provider import OllamaEmbeddingProvider
from app.vector_db.ollama_evidence_generator import DIGEST, MODEL
from app.vector_db.registry_answer import _object
from tests.answer_evaluation import canonical
from tests.integration.registry_retrieval_probe import EXPECTED

PROFILE = Profile(
    namespace="postcards-demo",
    revision=1,
    embedding=Model.NOMIC,
    embedding_digest=EXPECTED.model_sha256,
    preprocessing=1,
    generation=Model.LLAMA,
    generation_digest=DIGEST,
    settings=2,
    prompt=2,
    output_schema=2,
    validation_policy=2,
    language="en",
)
THRESHOLD = 0.95
QUESTIONS = (Question.OPEN, Question.SHOW, Question.CLOSE, Question.HIDE) * 2
SCHEDULE = (("warm", Question.OPEN),) + tuple(
    (arm, q)
    for index, q in enumerate(QUESTIONS)
    for arm in (("A", "B") if index % 2 == 0 else ("B", "A"))
)
ANSWERS = (Article.OPEN.value, Article.CLOSE.value)
INSTRUCTIONS = (
    'Return one JSON object with only the key "answer". Choose the matching '
    "fictional FAQ answer and copy its exact text including punctuation as "
    "the value. Omit the label and any explanation.\n"
    f"Open or show: {Article.OPEN.value}\nClose or hide: {Article.CLOSE.value}"
)


def chat(question):
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": question.value},
        ],
        "stream": False,
        "format": {
            "type": "object",
            "properties": {"answer": {"type": "string", "enum": list(ANSWERS)}},
            "required": ["answer"],
            "additionalProperties": False,
        },
        "options": {"temperature": 0.0, "seed": 42, "num_ctx": 2048, "num_predict": 64},
    }


def payload(kind, question):
    if kind == "chat":
        return chat(question) | {"tools": []}
    return {"model": EXPECTED.model_name, "input": [question.value], "truncate": False}


def fingerprint():
    manifest = [
        PROFILE.fingerprint,
        THRESHOLD,
        [(arm, q.name, payload("embed", q), payload("chat", q)) for arm, q in SCHEDULE],
    ]
    return sha256(canonical(manifest).encode()).hexdigest()


FROZEN = "f76da375908c0cd83b8fda43e47c033c7781693b746cd6d23ac410d918132bcf"


def enabled(env, mode):
    if mode not in ("PG", "MODELS"):
        return False
    return all(
        env.get(name) == value
        for name, value in {
            "PYTHON_DOTENV_DISABLED": "1",
            "SENTINEL_TEST_PG17": "1",
            "SENTINEL_TEST_KAFKA": "0",
            "SENTINEL_TEST_MCP_STDIO": "0",
            "SENTINEL_TEST_INTEGRATED_DEMO": "0",
            "SENTINEL_TEST_CACHE_PG": "1" if mode == "PG" else "0",
            "SENTINEL_TEST_CACHE_MODELS": "1" if mode == "MODELS" else "0",
        }.items()
    )


def approved_endpoint(env):
    if not enabled(env, "MODELS") or any(
        env.get(k) for k in ("OLLAMA_HOST", "OLLAMA_API_KEY")
    ):
        raise ValueError("Missing exclusive model authorization or unsafe environment")
    return local_origin(env.get("SENTINEL_PROBE_ENDPOINT", ""))


def local_origin(endpoint):
    try:
        url = httpx.URL(endpoint)
        address = IPv4Address(url.host)
        if endpoint == f"http://{address}:11434" and any(
            address in IPv4Network(net)
            for net in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ):
            return endpoint
    except (ValueError, httpx.InvalidURL):
        pass
    raise ValueError("Expected approved local IPv4 Ollama origin")


class Guard:
    """Two initialization reads, then one closed slot at a time."""

    def __init__(self, endpoint):
        if fingerprint() != FROZEN:
            raise ValueError("Changed benchmark manifest")
        self.origin = httpx.URL(endpoint)
        self.counts = {"tags": 0, "embed": 0, "chat": 0}
        self.responses = Counter()
        self.index = -1
        self.phase = "init"
        self.calls = []
        self.failed = False

    def require(self, ok):
        if self.failed or not ok:
            self.failed = True
            raise RuntimeError("Invalid controlled request schedule")

    def start(self):
        self.require(self.phase == "idle" and self.index + 1 < len(SCHEDULE))
        self.index += 1
        self.phase = "before"
        self.calls = []

    def finish(self, expected):
        self.require(self.phase == "before" and self.calls == expected)
        arm, _ = SCHEDULE[self.index]
        allowed = {
            "warm": [["embed", "chat"]],
            "A": [["chat"]],
            "B": [[], ["embed"], ["embed", "chat"]],
        }
        self.require(self.calls in allowed[arm])
        self.phase = "idle"

    async def response(self, response):
        self.responses[str(response.status_code)] += 1
        self.require(
            response.status_code == 200 and "set-cookie" not in response.headers
        )

    async def __call__(self, request):
        headers = request.headers
        self.require(
            headers.get_list("host") == [self.origin.netloc.decode("ascii")]
            and not any(
                k in headers for k in ("authorization", "proxy-authorization", "cookie")
            )
        )
        if self.phase in ("init", "before", "after"):
            self.require(
                request.method == "GET"
                and request.url == self.origin.copy_with(path="/api/tags")
                and not request.content
                and self.counts["tags"] < 54
            )
            self.counts["tags"] += 1
            if self.phase == "init":
                if self.counts["tags"] == 2:
                    self.phase = "idle"
            elif self.phase == "after":
                self.phase = "before"
            else:
                arm, _ = SCHEDULE[self.index]
                self.require(len(self.calls) < (1 if arm == "A" else 2))
                self.phase = "post"
            return
        self.require(self.phase == "post" and request.method == "POST")
        arm, q = SCHEDULE[self.index]
        kind = "chat" if arm == "A" or self.calls else "embed"
        try:
            body = canonical(json.loads(request.content, object_pairs_hook=_object))
        except (ValueError, RecursionError):
            self.require(False)
        self.require(
            request.url == self.origin.copy_with(path="/api/" + kind)
            and body == canonical(payload(kind, q))
            and self.counts[kind] < (17 if kind == "chat" else 9)
        )
        self.counts[kind] += 1
        self.calls.append(kind)
        self.phase = "after"


async def verify_generator(client):
    catalog = await client.list()
    if [m.digest for m in catalog.models if m.model == MODEL] != [DIGEST]:
        raise RuntimeError("Generation identity mismatch")


def parse_answer(content):
    """Validate the wire format only. Each caller still checks the question."""
    try:
        obj = json.loads(content, object_pairs_hook=_object)
    except (ValueError, RecursionError):
        raise ValueError("Invalid FAQ JSON") from None
    if (
        type(obj) is not dict
        or obj.keys() != {"answer"}
        or type(obj["answer"]) is not str
        or obj["answer"] not in ANSWERS
    ):
        raise ValueError("Invalid FAQ answer object")
    return obj["answer"]


def faq_route(client):
    async def call(text, obs):
        question = Question(text)
        await verify_generator(client)
        observer = _Observer(obs, Model.LLAMA)
        observer.begin()
        response = await client.chat(**chat(question))
        observer.received(response)
        await verify_generator(client)
        if response.model != MODEL:
            raise RuntimeError("Generation identity mismatch")
        observer.verified()
        msg = response.message
        if (
            response.done is not True
            or response.done_reason != "stop"
            or msg.role != "assistant"
            or msg.tool_calls
            or msg.tool_name
            or msg.images
            or msg.thinking
            or type(msg.content) is not str
        ):
            raise ValueError("Invalid generation completion")
        return parse_answer(msg.content)

    return Route(Model.LLAMA, call, DIGEST)


def attempt(request):
    if request is None or not request.attempts:
        return None
    (a,) = request.attempts
    return {
        "requested": request.requested.value,
        "effective": a.effective.value if a.effective else None,
        "outcome": a.outcome.value,
        "dispatched": a.dispatched,
        "elapsed_s": request.elapsed_seconds,
        "attempt_s": a.elapsed_seconds,
        "provider_s": a.provider_seconds,
        **{
            key: {"source": count.source.value, "value": count.value}
            for key, count in (("input", a.input_tokens), ("output", a.output_tokens))
        },
    }


def sample(arm, q, elapsed, valid, generation, embedding=None, report=None):
    outcome = report.outcome if report else generation.outcome
    if outcome is Outcome.SUCCESS and not valid:
        outcome = Outcome.FAILURE
    return {
        "arm": arm,
        "variant": q.name,
        "elapsed_s": elapsed,
        "valid": valid,
        "generation": attempt(generation),
        "embedding": attempt(embedding),
        "outcome": outcome.value,
        "decision": report.decision.value if report else None,
        "lookup_s": report.lookup_seconds if report else None,
        "avoided": bool(report and report.avoided_generation),
        "rejected_exact": bool(report and report.rejected_exact),
        "rejected_semantic": report.rejected_semantic if report else 0,
        "storage_failed": bool(report and report.storage_failed),
    }


def usage(rows, operation):
    attempts = [row[operation] for row in rows if row[operation] is not None]
    totals = {
        "attempts": len(attempts),
        "elapsed_s": sum(a["elapsed_s"] for a in attempts),
        "model": (
            PROFILE.embedding if operation == "embedding" else PROFILE.generation
        ).value,
    }
    for key in ("input", "output"):
        counts = [a[key] for a in attempts]
        known = [c["value"] for c in counts if c["source"] == Source.REPORTED]
        totals[key] = {
            "coverage": dict(Counter(c["source"] for c in counts)),
            "reported_subtotal": sum(known) if known else None,
            "complete_total": sum(known)
            if known and len(known) == len(counts)
            else None,
        }
    return totals


def summarize(rows):
    seconds = [r["elapsed_s"] for r in rows]
    valid = sum(r["valid"] for r in rows)
    result = {
        "requests": len(rows),
        "valid": valid,
        "failed": len(rows) - valid,
        "latency_s": {
            "min": min(seconds),
            "median": median(seconds),
            "max": max(seconds),
        },
        "generation": usage(rows, "generation"),
        "embedding": usage(rows, "embedding"),
    }
    if rows[0]["arm"] == "B":
        counts = Counter(r["decision"] for r in rows)
        eligible = len(rows) - counts[Decision.BYPASS]
        hits = counts[Decision.EXACT] + counts[Decision.SEMANTIC]
        result["cache"] = {
            "decisions": {d.value: counts[d] for d in Decision},
            "hits": hits,
            "eligible": eligible,
            "hit_rate": hits / eligible if eligible else None,
            "exact_rate": counts[Decision.EXACT] / eligible if eligible else None,
            "semantic_rate": counts[Decision.SEMANTIC] / eligible if eligible else None,
            "lookup_s": sum(r["lookup_s"] for r in rows),
            **{
                key: sum(r[key] for r in rows)
                for key in (
                    "avoided",
                    "rejected_exact",
                    "rejected_semantic",
                    "storage_failed",
                )
            },
        }
    return result


async def compare(store, client, guard, report):
    encoder = OllamaEmbeddingProvider(client, EXPECTED)
    await encoder.initialize()
    await verify_generator(client)
    route = embeddings(encoder)

    async def guarded_embed(texts, observation):
        # PublicFAQ can normally fall through to generation on encoder errors.
        # Do not permit another HTTP request after a failed benchmark embedding.
        try:
            return await route.call(texts, observation)
        except (Exception, asyncio.CancelledError):
            guard.failed = True
            raise

    encode = replace(route, call=guarded_embed)
    generate = faq_route(client)
    baseline = Gateway(generate)
    warm = Gateway(encode)
    faq = PublicFAQ(
        store,
        PROFILE,
        encode,
        generate,
        min_similarity=THRESHOLD,
        allow_generation=True,
    )
    rows = report["rows"]
    clock = asyncio.get_running_loop().time
    try:
        for arm, q in SCHEDULE:
            guard.start()
            start = clock()
            deadline = start + 60
            cache = None
            embedding = None
            if arm == "B":
                answer = await faq.answer(q, deadline=deadline)
                cache = answer.report
                embedding, generation = cache.embedding, cache.generation
                valid = (
                    cache.outcome is Outcome.SUCCESS
                    and answer.text == APPROVED[q].value
                )
            else:
                if arm == "warm":
                    embedding = (await warm.run((q.value,), deadline=deadline)).record
                    guard.require(embedding.outcome is Outcome.SUCCESS)
                direct = await baseline.run(q.value, deadline=deadline)
                generation = direct.record
                valid = (
                    generation.outcome is Outcome.SUCCESS
                    and direct.value == APPROVED[q].value
                )
            elapsed = clock() - start
            row = sample(arm, q, elapsed, valid, generation, embedding, cache)
            if arm == "warm":
                report["warmup"] = row
            else:
                rows.append(row)
            expected = {"warm": ["embed", "chat"], "A": ["chat"]}.get(arm)
            if cache:
                expected = {
                    Decision.EXACT: [],
                    Decision.SEMANTIC: ["embed"],
                    Decision.MISS: ["embed", "chat"],
                }.get(cache.decision)
            guard.finish(expected)
            guard.require(
                guard.calls
                == (["embed"] if row["embedding"] else [])
                + (["chat"] if row["generation"] else [])
            )
            guard.require(
                elapsed < 60
                and not row["storage_failed"]
                and (not embedding or embedding.outcome is Outcome.SUCCESS)
                and (not generation or generation.attempts[0].effective is Model.LLAMA)
            )
        guard.require(
            guard.index == len(SCHEDULE) - 1
            and len(rows) == 16
            and guard.responses.total() == sum(guard.counts.values())
        )
        a, b = (summarize([r for r in rows if r["arm"] == arm]) for arm in ("A", "B"))
        report.update(
            outputs_valid=report["warmup"]["valid"]
            and not a["failed"]
            and not b["failed"],
            A=a,
            B=b,
            comparison={
                "median_s_B_minus_A": b["latency_s"]["median"]
                - a["latency_s"]["median"],
                "generation_attempts_B_minus_A": b["generation"]["attempts"]
                - a["generation"]["attempts"],
            },
        )
    finally:
        async with asyncio.timeout(15):
            await asyncio.gather(baseline.aclose(), warm.aclose(), faq.aclose())
        report["gateways_drained"] = True


async def measure(store, report, *, transport=None):
    """The only client factory. Offline tests inject a MockTransport."""
    if transport is None:
        endpoint = approved_endpoint(os.environ)
    elif type(transport) is httpx.MockTransport:
        endpoint = "http://127.0.0.1:11434"
    else:
        raise ValueError("Expected offline mock transport")
    guard = Guard(endpoint)
    report.update(
        manifest=FROZEN,
        threshold=THRESHOLD,
        rows=[],
        wire=guard.counts,
        responses=guard.responses,
        client_closed=False,
        gateways_drained=False,
        paid_api_used=False,
        estimated_api_cost=None,
        reconciled_billed_api_cost=None,
        local_operating_cost=None,
        energy=None,
    )
    client = AsyncClient(
        host=endpoint,
        timeout=httpx.Timeout(20, connect=5, write=5, pool=5),
        trust_env=False,
        follow_redirects=False,
        transport=transport,
        event_hooks={"request": [guard], "response": [guard.response]},
    )
    try:
        async with asyncio.timeout(600):
            await compare(store, client, guard, report)
    finally:
        async with asyncio.timeout(15):
            await client._client.aclose()
        if not client._client.is_closed:
            raise RuntimeError("Client cleanup incomplete")
        report["client_closed"] = client._client.is_closed
