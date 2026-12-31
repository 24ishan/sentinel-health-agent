"""Offline opt-in composition with real LangChain code, mock HTTP and no DB."""

import asyncio
import json
import sys
from functools import partial
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from langchain_core.documents import Document
from langchain_postgres.v2.async_vectorstore import AsyncPGVectorStore
from langsmith import tracing_context

from tests.unit.test_api_lifecycle import CHAT, PDF, serve
from tests.unit import test_api_lifecycle as lifecycle
from tests.unit.test_api_lifecycle import isolated_app as isolated_app

api = lifecycle.api
HOST = "http://synthetic.invalid:11434"
SECRET = "synthetic-private-text"


@pytest.fixture
def runtime(api, monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    api.env.update(
        VECTOR_TABLE_NAME="synthetic",
        OLLAMA_HOST=HOST,
        LLM_MODEL="llama3.2",
        MEDICAL_EMBEDDING_MODEL="nomic-embed-text",
    )
    sys.modules.pop("app.backend.services.rag_service")
    rag = import_module("app.backend.services.rag_service")
    legacy = import_module("app.backend.model_gateway.legacy")
    records = []
    calls = []
    stores = []
    pg = SimpleNamespace(close=AsyncMock(), ainit_vectorstore_table=AsyncMock())
    monkeypatch.setattr(
        "sqlalchemy.ext.asyncio.create_async_engine", Mock(return_value=pg)
    )
    monkeypatch.setattr(rag.PGEngine, "from_engine", Mock(return_value=pg))

    async def create(**kwargs):
        # Run the actual implicit query and document embedding paths. Replace
        # only the downstream database operations and skip schema inspection.
        store = AsyncPGVectorStore.__new__(AsyncPGVectorStore)
        store.embedding_service = kwargs["embedding_service"]
        store.hybrid_search_config = None
        store.asimilarity_search_by_vector = AsyncMock(return_value=[])
        store.aadd_embeddings = AsyncMock(return_value=[])
        stores.append(store)
        return store

    monkeypatch.setattr(rag.PGVectorStore, "create", create)
    factory = partial(legacy.LegacyGateway, measure=records.append)
    api.app.state.model_gateway_factory = factory
    state = SimpleNamespace(
        rag=rag,
        factory=factory,
        records=records,
        calls=calls,
        stores=stores,
        pg=pg,
        fault=None,
        legacy=legacy,
    )

    async def handle(_, request):
        assert request.url.host == "synthetic.invalid"
        body = json.loads(request.content)
        calls.append(body)
        endpoint = request.url.path
        if state.fault:
            failed = await state.fault(endpoint)
            if failed is not None:
                return failed
        response = dict(
            model=body["model"] + ":latest",
            prompt_eval_count=7,
            eval_count=3,
            total_duration=250000000,
            done=True,
            done_reason="stop",
        )
        if endpoint == "/api/embed":
            response["embeddings"] = [
                [i + 1.0] * 768 for i in range(len(body["input"]))
            ]
        elif endpoint == "/api/generate":
            response["response"] = SECRET
        else:
            assert endpoint == "/api/chat"
            message = dict(role="assistant", content=SECRET)
            if sum("messages" in c for c in calls) == 1:
                message["content"] = ""
                message["tool_calls"] = [
                    {
                        "function": {
                            "name": "search_medical_knowledge",
                            "arguments": {"query": SECRET},
                        }
                    }
                ]
            response["message"] = message
        return httpx.Response(200, json=response)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    with tracing_context(enabled=False):
        yield state


def test_ambient_api_key_isolated_across_legacy_clients(runtime, monkeypatch):
    # Simulate only the SDK's lookup, without changing the process environment.
    credential = "synthetic-ambient-credential"
    sdk = import_module("ollama._client")
    lookup = Mock(side_effect={"OLLAMA_API_KEY": credential}.get)
    monkeypatch.setattr(sdk, "os", SimpleNamespace(getenv=lookup))
    transport = httpx.AsyncHTTPTransport.handle_async_request
    paths = []

    async def inspect_request(self, request):
        paths.append(request.url.path)
        assert "authorization" not in request.headers
        assert "proxy-authorization" not in request.headers
        assert credential not in str(request.url)
        assert all(credential not in value for value in request.headers.values())
        assert credential.encode() not in request.content
        return await transport(self, request)

    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", inspect_request
    )
    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", Mock(side_effect=AssertionError)
    )

    async def run():
        owner = runtime.factory(
            host=HOST, generation="llama3.2", embedding="nomic-embed-text"
        )
        try:
            chat = owner.bind_tools([], HOST, "llama3.2")
            for _ in range(2):
                await owner.generate("synthetic")
                await owner.chat(chat, [("user", "synthetic")])
                await owner.aembed_query("synthetic")
            assert paths == ["/api/generate", "/api/chat", "/api/embed"] * 2
            lookup.assert_any_call("OLLAMA_API_KEY", None)
            assert len(owner._clients) == 3
            for model in owner._clients.values():
                for client in (model._client._client, model._async_client._client):
                    assert "authorization" not in client.headers
            assert credential not in repr(runtime.records)
        finally:
            await owner.aclose()

    asyncio.run(run())


def test_shared_rag_health_and_implicit_queries(runtime):
    async def run():
        rag = runtime.rag.MedicalRAG(gateway_factory=runtime.factory)
        await rag.initialize()
        assert (await rag.health_check())["status"] == "healthy"
        assert await rag.retrieve_guidelines(125) == []
        assert await rag.generate_once(SECRET) == SECRET
        assert (await rag._call_ollama_embeddings("abc")) == [1.0] * 768
        assert len(runtime.calls) == len(runtime.records) == 5
        assert [c["model"] for c in runtime.calls] == [
            "nomic-embed-text",
            "llama3.2",
            "nomic-embed-text",
            "llama3.2",
            "nomic-embed-text",
        ]
        assert len({r.request_id for r in runtime.records}) == 5
        assert SECRET not in repr(runtime.records)
        for record in runtime.records:
            (attempt,) = record.attempts
            assert attempt.dispatched is True
            assert attempt.effective.value == record.requested.value + ":latest"
            assert attempt.input_tokens.value == 7
            assert attempt.provider_seconds == 0.25
            assert attempt.cost.amount is None
            if record.operation == "embed":
                assert attempt.output_tokens.source == "not_applicable"
            else:
                assert attempt.output_tokens.value == 3
        clients = list(rag.gateway._clients.values())
        for model in clients:
            assert all(model._async_client._client.timeout.as_dict().values())
        await rag.close()
        await rag.close()
        runtime.pg.close.assert_awaited_once()
        for model in clients:
            assert model._async_client._client.is_closed
            assert model._client._client.is_closed

    asyncio.run(run())


def test_api_chat_knowledge_history_and_upload(
    api, runtime, monkeypatch, tmp_path, caplog
):
    monkeypatch.chdir(tmp_path)
    pdf = import_module("app.vector_db.ingest_pdf")
    loader = Mock()
    loader.load.return_value = [Document(page_content=s) for s in ("first", "second")]
    monkeypatch.setattr(pdf, "PyPDFLoader", Mock(return_value=loader))

    async def run():
        async with serve(api) as client:
            await api.app.state.rag_task
            owner = api.app.state.rag_service.gateway
            response = await client.post("/chat", json=CHAT)
            assert response.status_code == 200
            assert response.json()["reply"] == SECRET
            assert response.json()["tools_used"] == ["search_medical_knowledge"]
            first, query, second = runtime.calls
            assert first["options"]["num_predict"] == 512
            assert first["options"]["temperature"] == 0.1
            assert len(first["tools"]) == 4
            assert first["messages"][0]["role"] == "system"
            assert second["messages"][-1]["role"] == "tool"
            assert query["input"] == [SECRET]
            assert runtime.records[0].attempts[0].output_tokens.value == 3
            follow = await client.post("/chat", json={**CHAT, "message": "again"})
            assert follow.status_code == 200
            assert runtime.calls[-1]["messages"][-2]["content"] == SECRET
            for _ in range(2):
                upload = await client.post("/upload", files=PDF)
                assert upload.status_code == 200
                assert [c["input"] for c in runtime.calls[-3:]] == [
                    ["test"],
                    [""],
                    ["first", "second"],
                ]
                store = runtime.stores[-1]
                assert store.embedding_service is owner
                texts, vectors = store.aadd_embeddings.await_args.args
                assert texts == ["first", "second"]
                assert vectors == [[1.0] * 768, [2.0] * 768]
                assert runtime.records[-1].embedding_items == 2
            assert len(runtime.calls) == len(runtime.records)
            assert SECRET not in repr(runtime.records)
            assert "example.pdf" not in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["timeout", "generate", "embed", "invalid", None])
def test_durable_worker_classification(runtime, failure):
    alerts = import_module("app.backend.services.alert_enrichment")
    workers = import_module("app.backend.services.enrichment_worker")
    stores = import_module("app.backend.services.enrichment_store")

    async def fault(path):
        if failure == "timeout" and path == "/api/generate":
            raise httpx.ReadTimeout(SECRET)
        if path == f"/api/{failure}":
            return httpx.Response(503, json={"error": SECRET})
        if failure == "invalid" and path == "/api/generate":
            return httpx.Response(200, json={"response": " ", "done": True})

    async def run():
        runtime.fault = fault
        rag = runtime.rag.MedicalRAG(gateway_factory=runtime.factory)
        await rag.initialize()
        rag.vector_store.asimilarity_search_by_vector.return_value = [
            Document(page_content=SECRET)
        ]
        generator = alerts.AlertEnrichment(None, rag)
        generator._load_context = AsyncMock(
            return_value=alerts._PatientContext(*(["x"] * 7))
        )
        store = SimpleNamespace(complete=AsyncMock(), retry=AsyncMock())
        job = SimpleNamespace(
            patient_id=SECRET, heart_rate=137, attempts=1, measurements=None
        )
        worker = workers.EnrichmentWorker(store, generator, workers.WorkerSettings())
        await worker._process(job)
        if failure is None:
            store.complete.assert_awaited_once_with(job, SECRET)
            store.retry.assert_not_awaited()
        else:
            store.complete.assert_not_awaited()
            store.retry.assert_awaited_once()
            assert (
                store.retry.await_args.args[1]
                is {
                    "embed": stores.ErrorCode.RETRIEVAL_FAILED,
                    "generate": stores.ErrorCode.INFERENCE_FAILED,
                    "timeout": stores.ErrorCode.TIMEOUT,
                    "invalid": stores.ErrorCode.INVALID_ADVICE,
                }[failure]
            )
        assert len(runtime.records) == (1 if failure == "embed" else 2)
        assert all(len(record.attempts) == 1 for record in runtime.records)
        assert SECRET not in repr(runtime.records)
        await rag.close()

    asyncio.run(run())


def test_explicit_profiles_and_no_legacy_fallback(runtime):
    async def run():
        with pytest.raises(ValueError, match="Unsupported"):
            runtime.factory(
                host=HOST, generation="unknown", embedding="nomic-embed-text"
            )
        gateway = runtime.factory(
            host=HOST, generation="llama3.2", embedding="nomic-embed-text"
        )
        with pytest.raises(ValueError, match="Incompatible"):
            gateway.check_embedding(HOST, "other")
        with pytest.raises(NotImplementedError):
            gateway.embed_query("x")
        await gateway.aclose()
        assert not runtime.calls

    asyncio.run(run())


@pytest.mark.parametrize("entry", ["api", "worker"])
def test_shutdown_budget_retains_slot_until_local_work_exits(
    runtime, api, entry, caplog
):
    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def stubborn(_):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()

        runtime.fault = stubborn
        if entry == "api":
            owner = runtime.factory(
                host=HOST, generation="llama3.2", embedding="nomic-embed-text"
            )
            rag = runtime.rag.MedicalRAG(shared_gateway=owner)
        else:
            rag = runtime.rag.MedicalRAG(gateway_factory=runtime.factory)
        task = asyncio.create_task(rag.generate_once(SECRET))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert runtime.records[0].outcome == "cancelled"
        assert runtime.records[0].attempts[0].dispatched is None
        try:
            if entry == "api":
                api.main.RAG_CLOSE_TIMEOUT = 0.02
                await api.main._close_rag(rag, owner)
                assert "API RAG cleanup failed" in caplog.text
            else:
                worker = import_module("app.backend.enrichment_worker")
                with pytest.raises(TimeoutError):
                    await worker._close(rag.close, 0.02)
            with pytest.raises(runtime.legacy.ModelUnavailable):
                await rag.generate_once("blocked")
            with pytest.raises(runtime.legacy.ModelUnavailable):
                await rag.embeddings.aembed_query("blocked")
            assert len(runtime.calls) == 1
            assert not rag.gateway._closing.done()
            client = next(iter(rag.gateway._clients.values()))._async_client._client
            assert not client.is_closed
        finally:
            release.set()
            if entry == "api":
                await owner.aclose()
            else:
                await rag.close()
        assert client.is_closed
        runtime.pg.close.assert_awaited_once()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_deadline_and_unavailable_usage(runtime, caplog):
    async def run():
        async def slow(_):
            await asyncio.Event().wait()

        runtime.fault = slow
        rag = runtime.rag.MedicalRAG(gateway_factory=runtime.factory)
        with pytest.raises(TimeoutError):
            async with runtime.rag.model_budget(0.05):
                async with runtime.rag.model_budget(5):
                    await rag.generate_once(SECRET)
        assert runtime.records[-1].outcome == "timeout"

        async def minimal(_):
            return httpx.Response(200, json={"response": SECRET, "done": True})

        runtime.fault = minimal
        assert await rag.generate_once(SECRET) == SECRET
        attempt = runtime.records[-1].attempts[0]
        assert attempt.effective is None
        assert attempt.input_tokens.value is attempt.output_tokens.value is None
        assert attempt.provider_seconds is None
        rag.gateway._measure = Mock(side_effect=ValueError(SECRET))
        assert await rag.generate_once(SECRET) == SECRET
        assert SECRET not in caplog.text
        await rag.close()

    asyncio.run(run())


@pytest.mark.parametrize("fault_path", ["/api/embed", "/api/generate"])
def test_degraded_probe_without_retries(runtime, fault_path):
    async def fault(path):
        if path == fault_path:
            return httpx.Response(503, json={"error": SECRET})

    async def run():
        runtime.fault = fault
        rag = runtime.rag.MedicalRAG(gateway_factory=runtime.factory)
        await rag.initialize()
        report = await rag.health_check()
        assert report["status"] == "degraded"
        assert report["embedding_model"] is (fault_path != "/api/embed")
        assert report["llm_model"] is (fault_path != "/api/generate")
        assert len(runtime.calls) == len(runtime.records) == 2
        assert SECRET not in repr(runtime.records) + repr(report)
        await rag.close()

    asyncio.run(run())


def test_direct_constructor_retains_configurability(runtime, monkeypatch):
    rag = runtime.rag
    monkeypatch.setattr(rag, "MEDICAL_EMBEDDING_MODEL", "custom-encoder")
    monkeypatch.setattr(rag, "LLM_MODEL", "custom-generator")
    monkeypatch.setattr(rag, "OllamaEmbeddings", Mock())
    monkeypatch.setattr(rag, "OllamaLLM", Mock())
    monkeypatch.setattr(rag.PGEngine, "from_connection_string", Mock())
    direct = rag.MedicalRAG()
    assert direct.gateway is None
    rag.OllamaEmbeddings.assert_called_once_with(model="custom-encoder")
    rag.OllamaLLM.assert_called_once_with(model="custom-generator")
    rag.PGEngine.from_connection_string.assert_called_once_with(rag.DATABASE_URL)
    assert not runtime.calls and not runtime.records


def test_failed_opt_in_cannot_bypass_gateway_for_upload(
    api, runtime, tmp_path, monkeypatch
):
    api.env["LLM_MODEL"] = "unrecognized"
    monkeypatch.setattr(runtime.rag, "LLM_MODEL", "unrecognized")
    monkeypatch.chdir(tmp_path)

    async def run():
        async with serve(api) as client:
            await api.app.state.rag_task
            assert api.app.state.rag_service is None
            assert (await client.post("/upload", files=PDF)).status_code == 503
            assert (await client.post("/chat", json=CHAT)).status_code == 503
            assert not runtime.calls

    asyncio.run(run())


def test_generation_and_chat_share_bounded_admission(runtime):
    async def run():
        occupied = asyncio.Event()
        release = asyncio.Event()

        async def hold(path):
            if len(runtime.calls) == 2:
                occupied.set()
            await release.wait()

        runtime.fault = hold
        rag = runtime.rag.MedicalRAG(gateway_factory=runtime.factory)
        active = [asyncio.create_task(rag.generate_once(SECRET)) for _ in range(2)]
        await occupied.wait()
        waiting = [asyncio.create_task(rag.generate_once(SECRET)) for _ in range(2)]
        await asyncio.sleep(0)
        try:
            bound = AsyncMock()
            with pytest.raises(runtime.legacy.ModelUnavailable):
                await rag.gateway.chat(bound, [])
            bound.ainvoke.assert_not_awaited()
            assert runtime.records[-1].outcome == "overloaded"
            assert not runtime.records[-1].attempts
        finally:
            release.set()
        assert await asyncio.gather(*active, *waiting) == [SECRET] * 4
        assert len(runtime.calls) == 4
        await rag.close()

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("bad", ["identity", "shape"])
def test_reject_unexpected_embedding_response(runtime, bad):
    async def fault(path):
        return httpx.Response(
            200,
            json={
                "model": SECRET if bad == "identity" else "nomic-embed-text",
                "embeddings": [[0.5] * (1 if bad == "shape" else 768)],
            },
        )

    async def run():
        runtime.fault = fault
        rag = runtime.rag.MedicalRAG(gateway_factory=runtime.factory)
        with pytest.raises(ValueError, match="Model operation failed"):
            await rag.embeddings.aembed_query("example")
        assert runtime.records[-1].outcome == "failure"
        assert SECRET not in repr(runtime.records)
        assert len(runtime.calls) == 1
        await rag.close()

    asyncio.run(run())


@pytest.mark.parametrize("missing", ["generation", "table"])
def test_upload_bootstrap_without_ready_rag(
    runtime, api, monkeypatch, tmp_path, missing
):
    monkeypatch.chdir(tmp_path)
    if missing == "generation":
        del api.env["LLM_MODEL"]
    else:
        monkeypatch.setattr(
            runtime.rag.MedicalRAG, "initialize", AsyncMock(side_effect=RuntimeError)
        )
    pdf = import_module("app.vector_db.ingest_pdf")
    monkeypatch.setattr(
        pdf.PostgresRAGManager,
        "index_file",
        AsyncMock(return_value={"status": "indexed"}),
    )

    async def run():
        async with serve(api) as client:
            await api.app.state.rag_task
            assert api.app.state.rag_service is None
            for _ in range(2):
                assert (await client.post("/upload", files=PDF)).status_code == 200
            owner = api.app.state.model_owner
            assert all(store.embedding_service is owner for store in runtime.stores)
            assert [call["input"] for call in runtime.calls] == [["test"], ["test"]]
        assert owner._closed

    asyncio.run(run())
