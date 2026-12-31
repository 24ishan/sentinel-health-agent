"""Exercise FastAPI in process with synthetic configuration and no live clients."""

import asyncio
import sys
from contextlib import asynccontextmanager
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import asyncpg
import pytest
from httpx import ASGITransport, AsyncClient, LocalProtocolError, ReadTimeout
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy.exc import DBAPIError, ProgrammingError
from ollama import RequestError, ResponseError

DB = dict.fromkeys(
    (
        "POSTGRES_HOST",
        "POSTGRES_USER_NAME",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "POSTGRES_CLINICAL_ALERTS_TABLE",
    ),
    "synthetic",
)
AI = dict.fromkeys(
    ("VECTOR_TABLE_NAME", "OLLAMA_HOST", "MEDICAL_EMBEDDING_MODEL", "LLM_MODEL"),
    "synthetic",
)
CHAT = {"patient_id": "p", "session_id": "s", "message": "history"}
PDF = {"file": ("example.pdf", b"synthetic", "application/pdf")}


def pop_app_modules():
    return {
        name: sys.modules.pop(name)
        for name in list(sys.modules)
        if name == "app" or name.startswith("app.")
    }


@pytest.fixture
def isolated_app():
    # Restore previous imports after the test's mocks are removed. Avoid reloading
    # third-party native modules or picking up preconfigured application globals.
    old = pop_app_modules()
    try:
        with patch("dotenv.load_dotenv"):
            yield
    finally:
        pop_app_modules()
        sys.modules.update(old)


@pytest.fixture
def api(isolated_app, monkeypatch):
    for name in (
        "kafka_consumer",
        "process_alerts",
        "kafka_delivery",
        "durable_kafka_consumer",
    ):
        monkeypatch.setitem(sys.modules, "app.backend.services." + name, None)
    env = DB.copy()
    engine = SimpleNamespace(dispose=AsyncMock())
    rag = SimpleNamespace(
        initialize=AsyncMock(), close=AsyncMock(), health_check=AsyncMock()
    )
    factory = Mock(return_value=rag)
    with patch("os.getenv", side_effect=env.get):
        config = import_module("app.utils.config")
    monkeypatch.setattr(config, "os", SimpleNamespace(getenv=env.get))
    with patch("sqlalchemy.ext.asyncio.create_async_engine", return_value=engine):
        main = import_module("app.backend.main")
    assert "app.backend.agent.chatbot_graph" not in sys.modules
    assert "app.vector_db.ingest_pdf" not in sys.modules
    assert "app.backend.services.rag_service" not in sys.modules
    monkeypatch.setitem(
        sys.modules,
        "app.backend.services.rag_service",
        SimpleNamespace(MedicalRAG=factory),
    )
    session = MagicMock()
    session.execute = AsyncMock(return_value=MagicMock())
    session.execute.return_value.scalars.return_value.all.return_value = []
    sessions = MagicMock()
    sessions.return_value.__aenter__.return_value = session
    monkeypatch.setattr(main, "AsyncSessionLocal", sessions)
    yield SimpleNamespace(
        app=main.app,
        main=main,
        env=env,
        engine=engine,
        session=session,
        rag=rag,
        factory=factory,
        core=main.core_router,
    )


@asynccontextmanager
async def serve(api):
    async with api.app.router.lifespan_context(api.app):
        async with AsyncClient(
            transport=ASGITransport(app=api.app), base_url="http://synthetic"
        ) as client:
            yield client


async def check_reads(client):
    for path in ("/patients", "/history"):
        response = await client.get(path)
        assert response.status_code == 200 and response.json() == []


def test_database_only_startup_and_health(api, caplog):
    async def scenario():
        async with serve(api) as client:
            await api.app.state.rag_task
            assert not hasattr(api.app.state, "kafka_service")
            api.factory.assert_not_called()
            await check_reads(client)
            health = await client.get("/health")
            assert health.status_code == 200
            body = health.json()
            assert body["api_ready"] and body["database_connected"]
            assert body["kafka_connected"] is body["kafka_task_running"] is None
            assert str(api.session.execute.call_args.args[0]) == "SELECT 1"
            assert (await client.get("/health/rag")).json()["status"] == "unavailable"
            assert (await client.post("/chat", json=CHAT)).status_code == 503
            assert (await client.post("/upload", files=PDF)).status_code == 503
            api.session.execute.side_effect = ConnectionError("private")
            failed = await client.get("/health")
            assert failed.status_code == 503 and not failed.json()["api_ready"]
            assert "private" not in failed.text
            api.rag.health_check.assert_not_called()

    asyncio.run(scenario())
    api.engine.dispose.assert_awaited_once()
    assert "private" not in caplog.text


async def stall(*args):
    await asyncio.Event().wait()


def test_slow_init_cancelled_and_joined_before_disposal(api):
    api.env.update(AI)
    events = []
    started = asyncio.Event()

    async def initialize():
        started.set()
        try:
            await stall()
        finally:
            events.append("cancelled")

    api.rag.initialize.side_effect = initialize
    api.rag.close.side_effect = lambda: events.append("closed")
    api.engine.dispose.side_effect = lambda: events.append("disposed")

    async def scenario():
        async with asyncio.timeout(3), serve(api) as client:
            await started.wait()
            assert (await client.get("/health/rag")).json()["status"] == "initializing"
            assert (await client.post("/chat", json=CHAT)).status_code == 503
            await check_reads(client)
            assert (await client.get("/health")).status_code == 200
            api.rag.health_check.assert_not_called()
        assert api.app.state.rag_task.cancelled()

    asyncio.run(scenario())
    assert events == ["cancelled", "closed", "disposed"]


@pytest.mark.parametrize("failure", [RuntimeError("private"), stall])
def test_failed_setup_releases_partial_resources(api, failure, caplog):
    api.env.update(AI)
    api.rag.initialize.side_effect = failure
    if failure is stall:
        api.main.RAG_INIT_TIMEOUT = 0.5
    api.rag.close.side_effect = RuntimeError("private")

    async def scenario():
        async with serve(api) as client:
            await api.app.state.rag_task
            api.rag.close.assert_awaited_once()
            assert (await client.get("/health/rag")).json()["status"] == "unavailable"
            await check_reads(client)
            assert (await client.post("/chat", json=CHAT)).status_code == 503

    asyncio.run(scenario())
    api.factory.assert_called_once()
    api.rag.close.assert_awaited_once()
    api.engine.dispose.assert_awaited_once()
    assert "private" not in caplog.text


def test_bounded_probes_and_close_failure(api, caplog):
    api.env.update(AI)
    api.core.DB_TIMEOUT = api.core.RAG_PROBE_TIMEOUT = 0.01
    api.session.execute.side_effect = stall
    api.rag.health_check.side_effect = stall
    api.rag.close.side_effect = RuntimeError("private")

    async def scenario():
        async with serve(api) as client:
            await api.app.state.rag_task
            assert (await client.get("/health")).status_code == 503
            api.rag.health_check.assert_not_called()
            report = (await client.get("/health/rag")).json()
            assert report["initialization"] == "initialized"
            assert report["status"] == "unhealthy"

    asyncio.run(scenario())
    api.rag.close.assert_awaited_once()
    api.engine.dispose.assert_awaited_once()
    assert "private" not in caplog.text


def test_configured_chat_cache_and_runtime_failures(api, monkeypatch, caplog):
    api.env.update(AI)
    api.rag.health_check.return_value = {"status": "healthy", "llm_model": True}
    answer = SimpleNamespace(
        content="reply", tool_calls=[{"name": "get_recent_alerts"}]
    )
    graph = SimpleNamespace(ainvoke=AsyncMock(return_value={"messages": [answer]}))
    builder = Mock()
    builder.return_value.build.return_value = graph
    monkeypatch.setitem(
        sys.modules,
        "app.backend.agent.chatbot_graph",
        SimpleNamespace(ChatbotGraphBuilder=builder),
    )

    async def scenario():
        async with serve(api) as client:
            await api.app.state.rag_task
            assert (await client.get("/health/rag")).json()["status"] == "healthy"
            for _ in range(2):
                response = await client.post("/chat", json=CHAT)
                assert response.json() == {
                    "patient_id": "p",
                    "session_id": "s",
                    "reply": "reply",
                    "tools_used": ["get_recent_alerts"],
                }
            builder.assert_called_once()
            assert (
                graph.ainvoke.call_args.kwargs["config"]["configurable"]["thread_id"]
                == "s"
            )
            for error, expected in (
                (ConnectionError("private"), 503),
                (ResponseError("private", 503), 503),
                (ResponseError("private", 400), 500),
                (RequestError("private"), 500),
                (LocalProtocolError("private"), 500),
                (ReadTimeout("private"), 503),
                (RuntimeError("private"), 500),
            ):
                graph.ainvoke.side_effect = error
                response = await client.post("/chat", json=CHAT)
                assert response.status_code == expected
                assert "private" not in response.text
            await check_reads(client)
            assert (await client.delete("/chat/s")).status_code == 204

    asyncio.run(scenario())
    assert "private" not in caplog.text


def test_first_upload_without_chat_or_existing_table(
    api, monkeypatch, tmp_path, caplog
):
    api.env.update(AI)
    del api.env["LLM_MODEL"]
    monkeypatch.chdir(tmp_path)
    pdf = import_module("app.vector_db.ingest_pdf")
    pg = SimpleNamespace(ainit_vectorstore_table=AsyncMock())
    embeddings = SimpleNamespace(aembed_query=AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(pdf, "PGEngine", Mock(from_engine=Mock(return_value=pg)))
    monkeypatch.setattr(pdf, "OllamaEmbeddings", Mock(return_value=embeddings))
    monkeypatch.setattr(pdf, "PGVectorStore", Mock(create=AsyncMock()))
    index = AsyncMock(return_value={"status": "failed"})
    monkeypatch.setattr(pdf.PostgresRAGManager, "index_file", index)

    async def scenario():
        async with serve(api) as client:
            await api.app.state.rag_task
            assert api.app.state.rag_status == "unavailable"
            response = await client.post("/upload", files=PDF)
            assert response.status_code == 200
            assert response.json()["status"] == "Indexing scheduled"
            assert index.await_args.args[0].endswith("_example.pdf")
            pdf.PGEngine.from_engine.assert_called_once_with(api.engine)
            pg.ainit_vectorstore_table.assert_awaited_once_with(
                table_name="synthetic", vector_size=768
            )
            embeddings.aembed_query.assert_awaited_once()
            pdf.PGVectorStore.create.assert_awaited_once()
            pg.ainit_vectorstore_table.side_effect = ConnectionError("private")
            response = await client.post("/upload", files=PDF)
            assert response.status_code == 503 and "private" not in response.text
            index.assert_awaited_once()
            embeddings.aembed_query.side_effect = stall
            api.core.INDEX_SETUP_TIMEOUT = 0.05
            response = await client.post("/upload", files=PDF)
            assert response.status_code == 503
            index.assert_awaited_once()
            api.factory.assert_not_called()

    asyncio.run(scenario())
    assert not list(tmp_path.iterdir())
    assert "private" not in caplog.text


def test_knowledge_search_propagates_dependency_failure(api, caplog):
    store = SimpleNamespace(
        asimilarity_search=AsyncMock(side_effect=ReadTimeout("private"))
    )
    api.rag._get_store = AsyncMock(return_value=store)
    toolkit = api.main.chatbot_router.PatientToolkit(api.session, api.rag)
    with pytest.raises(ReadTimeout):
        asyncio.run(toolkit._tool_search_medical_knowledge("synthetic"))
    assert "private" not in caplog.text


@pytest.mark.parametrize(
    "tool, error, status",
    [
        ("get_patient_profile", asyncpg.CannotConnectNowError("private"), 503),
        ("get_medical_history", TimeoutError("private"), 503),
        (
            "get_recent_alerts",
            DBAPIError(None, None, asyncpg.ConnectionDoesNotExistError("private")),
            503,
        ),
        ("search_medical_knowledge", ReadTimeout("private"), 503),
        ("get_patient_profile", asyncpg.UndefinedTableError("private"), 500),
        ("get_medical_history", ProgrammingError("private", {}, ValueError()), 500),
        ("get_recent_alerts", TypeError("private"), 500),
        ("get_patient_profile", None, 200),
        ("get_medical_history", None, 200),
        ("get_recent_alerts", None, 200),
    ],
)
def test_chat_tool_execution(api, monkeypatch, caplog, tool, error, status):
    """Run the compiled graph and ToolNode. Only successful tools return to the model."""
    api.env.update(AI)
    graph = import_module("app.backend.agent.chatbot_graph")
    chat = Mock()
    monkeypatch.setattr(graph, "ChatOllama", chat)
    model = chat.return_value.bind_tools.return_value
    args = {"patient_id": "p"}
    if tool == "get_patient_profile":
        operation = api.session.get = AsyncMock(return_value=None)
    elif tool == "search_medical_knowledge":
        args = {"query": "synthetic"}
        operation = AsyncMock()
        api.rag._get_store = AsyncMock(
            return_value=SimpleNamespace(asimilarity_search=operation)
        )
    else:
        operation = api.session.execute
        operation.return_value.scalar_one_or_none.return_value = None
    operation.side_effect = error
    model.invoke.side_effect = [
        AIMessage(content="", tool_calls=[{"name": tool, "args": args, "id": "call"}]),
        AIMessage(content="reply"),
    ]

    async def scenario():
        async with serve(api) as client:
            await api.app.state.rag_task
            return await client.post("/chat", json=CHAT)

    response = asyncio.run(scenario())
    operation.assert_awaited_once()
    assert response.status_code == status
    assert "private" not in response.text + caplog.text
    if error is not None:
        model.invoke.assert_called_once()
        detail = "Chat unavailable" if status == 503 else "Chat processing failed"
        assert response.json() == {"detail": detail}
    else:
        assert model.invoke.call_count == 2
        result = model.invoke.call_args.args[0][-1]
        assert isinstance(result, ToolMessage) and result.content.startswith("No ")
        assert response.json()["reply"] == "reply"
        assert response.json()["tools_used"] == [tool]


def test_chat_patient_profile_result(api):
    patient = SimpleNamespace(
        id="p",
        full_name="Synthetic Patient",
        date_of_birth="2000-01-01",
        gender=None,
        contact_phone=None,
        contact_email=None,
    )
    api.session.get = AsyncMock(return_value=patient)
    toolkit = api.main.chatbot_router.PatientToolkit(api.session, api.rag)
    result = asyncio.run(toolkit._tool_get_patient_profile("p"))
    assert "Name: Synthetic Patient" in result
    assert "Phone: Not provided" in result


def test_medical_history_null_clears_and_omitted_fields_survive(api):
    async def scenario():
        row = SimpleNamespace(id=1, patient_id="p", allergies="old", notes="keep")
        api.session.get = AsyncMock(return_value=object())
        api.session.execute.return_value.scalar_one_or_none.return_value = row
        api.session.commit = AsyncMock()
        api.session.refresh = AsyncMock()
        async with serve(api) as client:
            response = await client.post(
                "/patients/p/history", json={"allergies": None, "past_surgeries": "new"}
            )
            assert response.status_code == 201
            assert response.json()["allergies"] is None
            assert (
                row.allergies is None
                and row.notes == "keep"
                and row.past_surgeries == "new"
            )
            api.session.commit.assert_awaited_once()
            api.session.refresh.assert_awaited_once_with(row)

    asyncio.run(scenario())


@pytest.mark.parametrize("existing", [True, False])
def test_demo_database_requires_fresh_schema(api, existing):
    from deploy.demo import initialize_database

    conn = SimpleNamespace(
        run_sync=AsyncMock(return_value=["patients"] if existing else []),
        execute=AsyncMock(),
    )
    api.engine.begin = MagicMock()
    api.engine.begin.return_value.__aenter__.return_value = conn
    if existing:
        with pytest.raises(RuntimeError, match="fresh database"):
            asyncio.run(initialize_database())
        conn.execute.assert_not_awaited()
    else:
        asyncio.run(initialize_database())
        assert conn.run_sync.await_count == 2
        assert conn.run_sync.await_args.kwargs == {"checkfirst": False}
        assert conn.execute.await_count == 2
        assert (
            str(conn.execute.await_args_list[0].args[0])
            == "CREATE EXTENSION IF NOT EXISTS vector"
        )
        insert = conn.execute.await_args.args[0]
        assert insert.compile().params["id"] == "PAT-DEMO0001"
    api.engine.dispose.assert_awaited_once()
