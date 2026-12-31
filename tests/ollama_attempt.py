"""Single-use LAN protocol for a synthetic enrichment attempt. No application DSN."""

import asyncio
import json
import math
from ipaddress import IPv4Address, IPv4Network

import httpx
from langchain_core.documents import Document
from sqlalchemy import text

from app.backend.services.prompts import ClinicalPrompts
from app.vector_db.ollama_evidence_generator import DIGEST, MODEL
from tests.integration.registry_retrieval_probe import EXPECTED

PATIENT = "Training simulator"
RATE = 130
CHUNKS = (
    "Simulation guideline A. For a high simulated heart rate, flag the training alert for review.",
    "Simulation guideline B. Record the simulator reading in the exercise log. This is a drill.",
)
QUERY = f"Clinical guidelines for heart rate of {RATE} BPM"
PINS = {EXPECTED.model_name: EXPECTED.model_sha256, MODEL: DIGEST}
# Two catalog reads bracket all inference. Each slot is consumed before dispatch.
SCHEDULE = (
    ("GET", "/api/tags", 5),
    ("POST", "/api/embed", 30),
    ("POST", "/api/embed", 30),
    ("POST", "/api/generate", 60),
    ("GET", "/api/tags", 5),
)


def require(condition):
    if not condition:
        raise RuntimeError("Ollama rehearsal check failed")


def lan_origin(value):
    try:
        url = httpx.URL(value)
        ip = IPv4Address(url.host)
        if (
            url.port is not None
            and 1 <= url.port <= 65535
            and value == f"http://{ip}:{url.port}"
            and any(
                ip in IPv4Network(net)
                for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            )
        ):
            return value
    except (ValueError, TypeError, httpx.InvalidURL, OverflowError):
        pass
    raise ValueError("Expected an explicit private LAN IPv4 HTTP origin and port")


def permitted(env):
    required = {
        "SENTINEL_TEST_PG17": "1",
        "SENTINEL_ATTEMPT_MODE": "ollama-once",
        "SENTINEL_TEST_KAFKA": "0",
        "SENTINEL_TEST_MCP_STDIO": "0",
        "SENTINEL_TEST_INTEGRATED_DEMO": "0",
        "SENTINEL_TEST_CACHE_PG": "0",
        "SENTINEL_TEST_CACHE_MODELS": "0",
        "SENTINEL_RETRIEVAL_EVALUATION": "0",
        "SENTINEL_ANSWER_EVALUATION": "0",
        "PYTHON_DOTENV_DISABLED": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
    }
    try:
        lan_origin(env.get("SENTINEL_ATTEMPT_ORIGIN", ""))
    except ValueError:
        return False
    return all(env.get(k) == v for k, v in required.items()) and not any(
        k.upper().startswith(
            ("POSTGRES", "PG", "OLLAMA", "LANGSMITH_API", "LANGCHAIN_API")
        )
        or k.upper().endswith("_PROXY")
        or k
        in (
            "DATABASE_URL",
            "DOCKER_CONTEXT",
            "SENTINEL_PROBE_ENDPOINT",
            "PYTEST_ADDOPTS",
        )
        for k in env
    )


def prompt(chunks):
    return ClinicalPrompts.get_enriched_advice_prompt(
        context="\n".join(chunks),
        heart_rate=RATE,
        patient_name=PATIENT,
        gender="Unknown",
        dob="Unknown",
        allergies="Unknown",
        current_medications="Unknown",
        chronic_conditions="Unknown",
        notes="Unknown",
    )


def body(slot, value=None):
    if slot in (0, 4):
        return b""
    if slot in (1, 2):
        payload = {
            "model": EXPECTED.model_name,
            "input": list(CHUNKS) if slot == 1 else [QUERY],
            "truncate": False,
        }
    else:
        require(slot == 3 and value in (prompt(CHUNKS), prompt(CHUNKS[::-1])))
        payload = {
            "model": MODEL,
            "prompt": value,
            "stream": False,
            "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 128},
        }
    return json.dumps(payload, separators=(",", ":")).encode()


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def validate(slot, data):
    require(type(data) is dict and "error" not in data)
    if slot in (0, 4):
        entries = data.get("models")
        require(type(entries) is list and all(type(m) is dict for m in entries))
        for tag, digest in PINS.items():
            rows = [m for m in entries if tag in (m.get("name"), m.get("model"))]
            require(len(rows) == 1)
            row = rows[0]
            require(
                row.get("name") == row.get("model") == tag
                and row.get("digest") == digest
            )
        return
    if slot == 3:
        output = data.get("response")
        require(data.get("model") == MODEL and data.get("done") is True)
        require(data.get("done_reason") == "stop")
        require(type(output) is str and output.strip() and "\x00" not in output)
        require(len(output.encode("utf-8")) <= 4096)
        return output
    require(data.get("model") == EXPECTED.model_name)
    vectors = data.get("embeddings")
    require(type(vectors) is list and len(vectors) == (2 if slot == 1 else 1))
    for v in vectors:
        require(type(v) is list and len(v) == 768)
        require(
            all(
                type(x) in (float, int) and math.isfinite(x) and abs(x) <= 1e6
                for x in v
            )
        )
        require(any(abs(x) > 1e-12 for x in v))
    return vectors


class Wire(httpx.AsyncBaseTransport):
    """Reject even a same-origin retry, unexpected path, payload or credential."""

    def __init__(self, origin, transport):
        self.origin = lan_origin(origin)
        self.transport = transport
        self.index = 0
        self.failed = False

    async def handle_async_request(self, request):
        slot = self.index
        require(not self.failed and slot < len(SCHEDULE))
        # Only a fully validated response can reopen the next slot.
        self.failed = True
        method, path, _ = SCHEDULE[slot]
        require(request.method == method and str(request.url) == self.origin + path)
        require(
            request.headers.get_list("host") == [self.origin.removeprefix("http://")]
        )
        require(
            set(request.headers)
            <= {
                "host",
                "accept",
                "accept-encoding",
                "connection",
                "user-agent",
                "content-type",
                "content-length",
            }
        )
        allowed = (
            (body(3, prompt(CHUNKS)), body(3, prompt(CHUNKS[::-1])))
            if slot == 3
            else (body(slot),)
        )
        require(request.content in allowed)
        lengths = request.headers.get_list("content-length")
        if request.content or lengths:
            require(lengths == [str(len(request.content))])
        self.index += 1
        return await self.transport.handle_async_request(request)

    async def call(self, client, slot, value=None):
        require(slot == self.index < len(SCHEDULE) and not self.failed)
        method, path, deadline = SCHEDULE[slot]
        try:
            async with asyncio.timeout(deadline):
                async with client.stream(
                    method,
                    self.origin + path,
                    content=body(slot, value),
                    headers={
                        "Accept-Encoding": "identity",
                        "Content-Type": "application/json",
                    },
                ) as response:
                    require(
                        response.status_code == 200
                        and "set-cookie" not in response.headers
                    )
                    require(
                        response.headers.get("content-encoding", "identity")
                        == "identity"
                    )
                    raw = bytearray()
                    async for part in response.aiter_bytes():
                        require(len(raw) + len(part) <= 262144)
                        raw.extend(part)
                    result = validate(
                        slot, json.loads(raw.decode(), object_pairs_hook=unique)
                    )
        except Exception:
            self.failed = True
            raise RuntimeError("Unconfirmed Ollama response") from None
        self.failed = False
        return result

    async def aclose(self):
        await self.transport.aclose()


class Backend:
    """Worker AdviceBackend with fixture-owned pgvector and restricted HTTP."""

    def __init__(self, sessions, wire, client):
        self.sessions = sessions
        self.wire = wire
        self.client = client

    async def seed(self):
        vectors = await self.wire.call(self.client, 1)
        async with self.sessions.begin() as session:
            await session.execute(
                text(
                    "INSERT INTO public.demo_guidelines VALUES "
                    "(:n, :content, CAST(CAST(:v AS text) AS vector))"
                ),
                [
                    {"n": n, "content": CHUNKS[n], "v": json.dumps(v)}
                    for n, v in enumerate(vectors)
                ],
            )

    async def retrieve_guidelines(self, heart_rate):
        require(heart_rate == RATE)
        vectors = await self.wire.call(self.client, 2)
        async with self.sessions() as session:
            rows = await session.scalars(
                text(
                    "SELECT content FROM public.demo_guidelines "
                    "ORDER BY embedding <=> CAST(CAST(:v AS text) AS vector), ordinal LIMIT 2"
                ),
                {"v": json.dumps(vectors[0])},
            )
            order = rows.all()
        require(tuple(order) in (CHUNKS, CHUNKS[::-1]))
        return [Document(page_content=chunk) for chunk in order]

    async def generate_once(self, value):
        return await self.wire.call(self.client, 3, value)


async def run_once(sessions, wire, client):
    """Drive exactly one real store claim and one worker slot, without the polling loop."""
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from app.backend.services.alert_enrichment import AlertEnrichment
    from app.backend.services.alert_ingestion import IngestionOutcome, ingest_event
    from app.backend.services.enrichment_store import (
        ClaimedJob,
        EnrichmentStore,
        Finalization,
    )
    from app.backend.services.enrichment_worker import EnrichmentWorker, WorkerSettings

    store = EnrichmentStore(
        sessions, max_attempts=1, lease_duration=timedelta(seconds=180)
    )
    await store.enable_tracing()
    backend = Backend(sessions, wire, client)
    settings = WorkerSettings(max_attempts=1, concurrency=1, generation_timeout=110)
    worker = EnrichmentWorker(store, AlertEnrichment(sessions, backend), settings)
    await wire.call(client, 0)
    await backend.seed()
    event = uuid4()
    status = await ingest_event(
        dict(
            event_id=str(event),
            patient_id="simulation",
            heart_rate=RATE,
            timestamp=datetime.now(timezone.utc).isoformat(),
            status="CRITICAL",
        ),
        sessions,
    )
    require(status is IngestionOutcome.INSERTED)
    job = await store.claim()
    require(isinstance(job, ClaimedJob) and job.event_id == event and job.attempts == 1)
    require(await worker._process(job) is Finalization.COMPLETED)
    await wire.call(client, 4)
    require(wire.index == len(SCHEDULE) and not wire.failed)
