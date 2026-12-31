"""No sockets, migrations, database drivers or model clients are invoked here."""

import asyncio
import json
import secrets
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import httpx
import pytest

from app.backend.services import alert_ingestion, enrichment_store
from app.backend.services.attempts import Measurements
from tests import ollama_attempt as demo
from tests.unit import test_alert_explorer as explorer
from tests.unit import test_operations as ops

http = ops.http
ORIGIN = "http://10.23.45.67:11434"  # MockTransport only.
GATES = dict(
    SENTINEL_TEST_PG17="1",
    SENTINEL_TEST_KAFKA="0",
    SENTINEL_TEST_MCP_STDIO="0",
    SENTINEL_TEST_INTEGRATED_DEMO="0",
    SENTINEL_TEST_CACHE_PG="0",
    SENTINEL_TEST_CACHE_MODELS="0",
    SENTINEL_RETRIEVAL_EVALUATION="0",
    SENTINEL_ANSWER_EVALUATION="0",
    PYTHON_DOTENV_DISABLED="1",
    PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    DOCKER_HOST="unix:///var/run/docker.sock",
    SENTINEL_ATTEMPT_MODE="ollama-once",
    SENTINEL_ATTEMPT_ORIGIN=ORIGIN,
)
CATALOG = {"models": [dict(name=k, model=k, digest=v) for k, v in demo.PINS.items()]}
VECTOR = [0.1] * 768
BATCH = dict(model=demo.EXPECTED.model_name, embeddings=[VECTOR, VECTOR])
QUERY = dict(BATCH, embeddings=[VECTOR])
ANSWER = dict(
    model=demo.MODEL, done=True, done_reason="stop", response="Synthetic text"
)
SCHEDULE = [CATALOG, BATCH, QUERY, ANSWER, CATALOG]


def test_approval_gates():
    assert demo.permitted(GATES)
    for name in GATES:
        assert not demo.permitted(GATES | {name: ""})
    for key in (
        "PGHOST",
        "DATABASE_URL",
        "OLLAMA_HOST",
        "OLLAMA_API_KEY",
        "POSTGRES_HOST",
        "HTTP_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "DOCKER_CONTEXT",
        "PYTEST_ADDOPTS",
    ):
        assert not demo.permitted(GATES | {key: "ambient"})


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "http://127.0.0.1:11434",
        "http://169.254.0.1:11434",
        "http://example.invalid:11434",
        "http://8.8.8.8:11434",
        "http://[::1]:11434",
        "http://user@10.0.0.1:11434",
        "http://10.0.0.1",
        "http://172.32.0.1:11434",
        ORIGIN + "/",
        ORIGIN + "?x=1",
        ORIGIN + "#x",
    ],
)
def test_origin(origin):
    assert not demo.permitted(GATES | {"SENTINEL_ATTEMPT_ORIGIN": origin})


@pytest.mark.parametrize(
    "change", ["host", "origin", "secret", "path", "post", "payload"]
)
def test_transport_rejects_before_send(change):
    sender = Mock()
    wire = demo.Wire(ORIGIN, httpx.MockTransport(sender))
    headers = {"host": "unexpected"} if change == "host" else {}
    if change == "secret":
        headers["authorization"] = "PRIVATE"
    request = httpx.Request(
        "POST" if change == "post" else "GET",
        ("http://10.0.0.2:11434" if change == "origin" else ORIGIN)
        + ("/api/pull" if change == "path" else "/api/tags"),
        headers=headers,
        content=b"PRIVATE" if change == "payload" else b"",
    )
    with pytest.raises(RuntimeError):
        asyncio.run(wire.handle_async_request(request))
    sender.assert_not_called()
    assert wire.failed


@pytest.mark.parametrize(
    "slot,reply",
    [
        (0, httpx.Response(307, headers={"Location": ORIGIN})),
        (0, httpx.Response(200, headers={"set-cookie": "a=b"}, json=CATALOG)),
        (0, httpx.Response(200, content=b"x" * 262145)),
        (0, httpx.Response(200, content=b'{"models":[],"models":[]}')),
        (0, {"models": CATALOG["models"] * 2}),
        (0, {"models": [dict(m, digest="wrong") for m in CATALOG["models"]]}),
        (1, dict(BATCH, embeddings=[VECTOR])),
        (1, dict(BATCH, model="other")),
        (2, dict(QUERY, embeddings=[[1.0]])),
        (2, dict(QUERY, embeddings=[[0] * 768])),
        (2, dict(QUERY, embeddings=[[True] * 768])),
        (3, dict(ANSWER, done=False)),
        (3, dict(ANSWER, done_reason="length")),
        (3, dict(ANSWER, model="other")),
        (3, dict(ANSWER, response=" ")),
        (3, httpx.ReadTimeout("PRIVATE")),
        (4, {"models": []}),
    ],
)
def test_uncertainty_aborts_no_retry(slot, reply):
    seen = []

    def send(req):
        index = len(seen)
        seen.append(req.method)
        result = reply if slot == index else SCHEDULE[index]
        if isinstance(result, Exception):
            raise result
        return (
            result
            if isinstance(result, httpx.Response)
            else httpx.Response(200, json=result)
        )

    async def run():
        wire = demo.Wire(ORIGIN, httpx.MockTransport(send))
        async with httpx.AsyncClient(transport=wire, follow_redirects=False) as client:
            with pytest.raises(RuntimeError, match="Unconfirmed"):
                for i in range(5):
                    await wire.call(client, i, demo.prompt(demo.CHUNKS))
            with pytest.raises(RuntimeError):
                await wire.call(client, wire.index)
            assert wire.failed

    asyncio.run(run())
    assert len(seen) == slot + 1 and seen.count("POST") <= 3


def test_worker_and_wire():
    seen = []

    def send(request):
        assert not {"authorization", "cookie", "proxy-authorization"} & set(
            request.headers
        )
        index = len(seen)
        seen.append((request.method, request.url.path))
        if index == 1:
            assert json.loads(request.content)["input"] == list(demo.CHUNKS)
        if index == 2:
            assert json.loads(request.content)["input"] == [demo.QUERY]
        if index == 3:
            assert json.loads(request.content)["prompt"] == demo.prompt(
                demo.CHUNKS[::-1]
            )
        return httpx.Response(200, json=SCHEDULE[index])

    async def run():
        wire = demo.Wire(ORIGIN, httpx.MockTransport(send))
        sessions = MagicMock()
        reader = sessions.return_value.__aenter__.return_value
        reader.scalars = AsyncMock(
            return_value=Mock(all=lambda: list(demo.CHUNKS[::-1]))
        )
        reader.execute = AsyncMock(
            return_value=Mock(
                one_or_none=lambda: SimpleNamespace(
                    full_name=demo.PATIENT,
                    gender=None,
                    date_of_birth=None,
                    allergies=None,
                    current_medications=None,
                    chronic_conditions=None,
                    notes=None,
                )
            )
        )
        writer = sessions.begin.return_value.__aenter__.return_value
        writer.execute = AsyncMock()
        store = AsyncMock()
        store.complete.return_value = enrichment_store.Finalization.COMPLETED

        async def ingest(data, factory):
            event = alert_ingestion.validate_event(data)
            now = datetime.now(timezone.utc)
            store.claim.return_value = enrichment_store.ClaimedJob(
                1,
                event.event_id,
                now,
                event.patient_id,
                event.heart_rate,
                event.status,
                1,
                uuid4(),
                now,
                Measurements(),
            )
            return alert_ingestion.IngestionOutcome.INSERTED

        config = SimpleNamespace(
            POSTGRES_PATIENTS_TABLE="patients",
            POSTGRES_MEDICAL_HISTORY_TABLE="medical_history",
            POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        )
        with (
            patch.dict("sys.modules", {"app.utils.config": config}),
            patch.object(alert_ingestion, "ingest_event", ingest),
            patch.object(
                enrichment_store, "EnrichmentStore", return_value=store
            ) as constructor,
        ):
            async with httpx.AsyncClient(transport=wire, trust_env=False) as client:
                await demo.run_once(sessions, wire, client)
                with pytest.raises(RuntimeError):
                    await wire.call(client, 0)
            assert constructor.call_args.kwargs["max_attempts"] == 1
        store.enable_tracing.assert_awaited_once()
        store.claim.assert_awaited_once()
        store.complete.assert_awaited_once()
        store.retry.assert_not_awaited()
        metrics = store.claim.return_value.measurements
        assert metrics.documents == 2 and metrics.generation_outcome == "OK"
        assert metrics.retrieval_ns >= 0 and metrics.generation_ns >= 0
        assert "<=>" in str(reader.scalars.await_args.args[0])
        assert len(writer.execute.await_args.args[1]) == 2

    asyncio.run(run())
    assert seen == [(method, path) for method, path, _ in demo.SCHEDULE]


def test_only_synthetic_prompt_allowed():
    with pytest.raises(RuntimeError):
        demo.body(3, "PRIVATE")


def test_real_source_banner_is_ephemeral(http):
    ui = ops.page()
    ui.radio[0].set_value("Alert explorer").run()
    http.side_effect = [
        ops.reply(body=explorer.payload(explorer.ROW) | {"verified_ollama": True}),
        ops.reply(403),
    ]
    for _ in range(2):
        ui.text_input[0].input(secrets.token_hex(20))
        ui.button[0].click().run()
        assert not ui.exception
        if ui.error:
            assert not ui.expander and not ui.info
        else:
            assert "Observed LAN Ollama" in ui.info[0].value
            assert "unobserved" in ui.info[0].value


def test_prompt_substitution_blocked_at_transport():
    async def run():
        sender = Mock()
        wire = demo.Wire(ORIGIN, httpx.MockTransport(sender))
        wire.index = 3
        request = httpx.Request(
            "POST",
            ORIGIN + "/api/generate",
            json={"model": demo.MODEL, "prompt": "PRIVATE"},
        )
        with pytest.raises(RuntimeError):
            await wire.handle_async_request(request)
        assert wire.failed
        sender.assert_not_called()

    asyncio.run(run())


def test_deadline_blocks_retry(monkeypatch):
    async def run():
        seen = []

        async def stalled(req):
            seen.append(req.method)
            await asyncio.Event().wait()

        monkeypatch.setattr(demo, "SCHEDULE", (("GET", "/api/tags", 0.02),))
        wire = demo.Wire(ORIGIN, httpx.MockTransport(stalled))
        async with httpx.AsyncClient(transport=wire) as client:
            with pytest.raises(RuntimeError, match="Unconfirmed"):
                await wire.call(client, 0)
            assert wire.failed and seen == ["GET"]

    asyncio.run(run())
