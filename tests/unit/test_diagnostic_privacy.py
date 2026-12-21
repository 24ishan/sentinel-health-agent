"""Direct calls with synthetic modules and clients. No application lifespan."""

import asyncio
import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.unit.test_api_lifecycle import pop_app_modules

SECRET = "fictional-private-marker"
HR = 98765


@pytest.fixture(scope="module")
def modules():
    old = pop_app_modules()
    try:
        sys.modules["app.utils.config"] = SimpleNamespace(
            POSTGRES_PATIENTS_TABLE="patients",
            POSTGRES_MEDICAL_HISTORY_TABLE="history",
            POSTGRES_CLINICAL_ALERTS_TABLE="alerts",
            DATABASE_URL="",
            VECTOR_TABLE_NAME="docs",
            MEDICAL_EMBEDDING_MODEL=SECRET,
            LLM_MODEL=SECRET,
            OLLAMA_HOST=SECRET,
            KAFKA_BOOTSTRAP_SERVERS=SECRET,
            KAFKA_CONSUMER_TOPIC=SECRET,
        )
        with patch("dotenv.load_dotenv"):
            from app.backend.agent import ChatbotGraphBuilder
            from app.backend.routers import chatbot, patients
            from app.backend.services import kafka_consumer, process_alerts, rag_service

            yield SimpleNamespace(
                graph=ChatbotGraphBuilder,
                chat=chatbot,
                patients=patients,
                kafka=kafka_consumer,
                process=process_alerts,
                rag=rag_service.MedicalRAG,
            )
    finally:
        pop_app_modules()
        sys.modules.update(old)


@pytest.fixture(autouse=True)
def diagnostics(caplog):
    caplog.set_level(logging.DEBUG, logger="sentinel_health_agent")
    yield
    records = [
        r for r in caplog.get_records("call") if r.name == "sentinel_health_agent"
    ]
    assert records
    for record in records:
        assert not record.exc_info and not record.exc_text and not record.stack_info
        for marker in (SECRET, str(HR)):
            assert marker not in record.getMessage() + repr(record.args)


@pytest.fixture
def factory():
    sessions = MagicMock()
    sessions.return_value.__aenter__.return_value = AsyncMock(spec=AsyncSession)
    return sessions


def test_patient_operations(modules, factory, caplog):
    async def scenario():
        p = modules.patients
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(session_factory=factory))
        )
        session = factory.return_value.__aenter__.return_value
        patient = await p.register_patient(p.PatientCreate(full_name=SECRET), request)
        assert patient.full_name == SECRET and patient.id not in caplog.text
        session.get.return_value = patient
        update = p.PatientUpdate(full_name=SECRET + "updated")
        assert await p.update_patient(SECRET, update, request) is patient
        result = session.execute.return_value = Mock()
        result.scalar_one_or_none.return_value = None
        payload = p.MedicalHistoryCreate(notes=SECRET)
        history = await p.upsert_medical_history(SECRET, payload, request)
        result.scalar_one_or_none.return_value = history
        assert await p.upsert_medical_history(SECRET, payload, request) is history
        assert session.commit.await_count == session.refresh.await_count == 4

    asyncio.run(scenario())
    for message in (
        "Patient registered",
        "Patient updated",
        "Creating medical history",
        "Updating medical history",
    ):
        assert message in caplog.messages


def test_chat_diagnostics_and_malformed_calls(modules, caplog):
    state = SimpleNamespace(chatbot_graphs={SECRET: object()})
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    asyncio.run(modules.chat.clear_session(SECRET, request))
    assert not state.chatbot_graphs
    graph = modules.graph.__new__(modules.graph)
    response = SimpleNamespace(content=SECRET, tool_calls=[{"name": SECRET}])
    graph._llm = Mock()
    graph._llm.invoke.return_value = response
    turn = {"patient_id": SECRET, "messages": []}
    result = graph._llm_node(turn)
    assert result["messages"] == [response]
    assert graph._route_after_llm(result) == "tool_executor"
    response.tool_calls = [{}]
    with pytest.raises(KeyError):
        graph._route_after_llm(result)
    graph._llm.invoke.return_value = object()
    with pytest.raises(AttributeError):
        graph._llm_node(turn)
    assert "Chat session cleared" in caplog.messages
    assert "Chat model response received" in caplog.messages
    assert "Chat model proposed tool calls: 1" in caplog.messages


def test_rag_diagnostics_and_propagation(modules, caplog):
    rag = modules.rag.__new__(modules.rag)
    rag.retrieve_guidelines = AsyncMock(return_value=[])
    assert asyncio.run(rag.get_clinical_advice(HR)).startswith("No clinical guidelines")
    rag.retrieve_guidelines.return_value = [SimpleNamespace(page_content=SECRET)]
    rag.llm = SimpleNamespace(ainvoke=AsyncMock(return_value=SECRET))
    assert asyncio.run(rag.get_clinical_advice(HR)) == SECRET
    error = RuntimeError(SECRET)
    rag.retrieve_guidelines.side_effect = error
    with pytest.raises(RuntimeError) as caught:
        asyncio.run(rag.get_clinical_advice(HR))
    assert caught.value is error
    with pytest.raises(ValueError, match=str(HR)):
        asyncio.run(rag.get_clinical_advice(-HR))
    assert "Heart rate outside configured range" in caplog.messages
    assert "No guideline documents found" in caplog.messages
    assert "Clinical advice retrieved" in caplog.messages
    assert "Clinical advice retrieval failed" in caplog.messages
    assert "Clinical advice validation failed" in caplog.messages


def test_legacy_processing_keeps_returned_errors(modules, factory, caplog):
    session = factory.return_value.__aenter__.return_value
    session.get.side_effect = RuntimeError(SECRET)
    store = SimpleNamespace(asimilarity_search=AsyncMock(return_value=[]))
    rag = SimpleNamespace(
        _get_store=AsyncMock(return_value=store),
        _call_ollama_llm=AsyncMock(return_value=SECRET),
    )
    service = modules.process.ProcessAlerts(factory, rag)
    data = {"patient_id": SECRET, "status": SECRET}

    def process(hr=HR):
        return asyncio.run(service.process_critical_alert(data, hr))

    assert process() == {"status": "success", "advice": SECRET, "saved": True}

    class MalformedStatus:
        def __format__(self, spec):
            raise ValueError(SECRET)

    data["status"] = MalformedStatus()
    assert process()["status"] == "partial_success"
    data["status"] = SECRET
    session.commit.side_effect = RuntimeError(SECRET)
    assert process() == {
        "status": "partial_success",
        "advice": SECRET,
        "saved_to_db": False,
        "db_error": SECRET,
    }
    assert str(HR) in process(-HR)["message"]
    for error, reason in [
        (TimeoutError(SECRET), "timeout"),
        (RuntimeError(SECRET), "unknown_error"),
    ]:
        rag._get_store.side_effect = error
        assert process() == {"status": "failed", "reason": reason, "message": SECRET}
    service._rag_agent = None
    with patch.object(modules.process, "MedicalRAG") as constructor:
        constructor.return_value.initialize = AsyncMock(
            side_effect=RuntimeError(SECRET)
        )
        assert process()["reason"] == "rag_service_unavailable"
    assert service._rag_agent is None
    for message in (
        "Clinical alert saved",
        "Failed to save clinical alert",
        "Could not fetch patient context",
        "RAG service timeout",
        "Unexpected alert processing failure",
        "Invalid alert input",
        "Failed to initialize RAG service",
    ):
        assert message in caplog.messages


def test_consumer_failures_and_cancellation(modules, caplog):
    kafka = modules.kafka
    processor = AsyncMock()
    consumer = kafka.KafkaConsumerService(processor)
    data = {"status": "WARNING", "patient_id": SECRET, "heart_rate": HR}
    processor.process_critical_alert.side_effect = RuntimeError(SECRET)
    asyncio.run(consumer._handle_record(data))
    processor.process_critical_alert.assert_awaited_once_with(data, HR)
    assert consumer._messages_processed == 0
    processor.process_critical_alert.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(consumer._handle_record(data))
    processor.process_critical_alert.side_effect = None
    asyncio.run(consumer._handle_record(data))
    assert consumer._messages_processed == 1
    client = consumer._consumer = Mock()
    client.close.side_effect = RuntimeError(SECRET)
    with (
        patch("asyncio.to_thread", side_effect=RuntimeError(SECRET)),
        patch("asyncio.sleep") as sleep,
    ):
        asyncio.run(consumer._poll_once())
        sleep.assert_awaited_once_with(1)
    consumer._close_consumer()
    assert not consumer.is_connected
    with (
        patch.object(
            kafka, "KafkaConsumer", side_effect=ConnectionError(SECRET)
        ) as connect,
        patch("asyncio.sleep") as sleep,
    ):
        asyncio.run(consumer._consume_loop())
        assert connect.call_count == kafka.KAFKA_MAX_RETRIES
        assert sleep.await_count == kafka.KAFKA_MAX_RETRIES - 1
    with (
        patch.object(kafka, "KafkaConsumer") as connect,
        patch("asyncio.to_thread", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(consumer._consume_loop())
        connect.return_value.close.assert_called_once()
    for message in (
        "Kafka consumer close failed",
        "Kafka record processing failed",
        "Kafka poll failed",
        "Kafka connection failed",
        "Max Kafka retries",
        "Kafka consumer cancelled",
    ):
        assert message in caplog.text


@pytest.fixture(params=["advice", "embeddings"])
def rag_call(modules, request):
    rag = modules.rag.__new__(modules.rag)
    if request.param == "embeddings":
        client = Mock()
        rag.embeddings = SimpleNamespace(embed_query=client)
        return lambda: rag._call_ollama_embeddings(SECRET), client, [0.5]

    rag.vector_store = SimpleNamespace(
        asimilarity_search=AsyncMock(
            return_value=[SimpleNamespace(page_content=SECRET)]
        )
    )
    client = AsyncMock()
    rag.llm = SimpleNamespace(ainvoke=client)
    return lambda: rag.get_clinical_advice(HR), client, SECRET


@pytest.mark.parametrize(
    "error,attempts,message",
    [
        (ConnectionError(SECRET), 3, "All 3 attempts failed"),
        (LookupError(SECRET), 1, "Non-retriable error"),
    ],
)
def test_rag_inference_errors(rag_call, caplog, error, attempts, message):
    invoke, client, _ = rag_call
    client.side_effect = error
    with patch("asyncio.sleep") as sleep, pytest.raises(type(error)) as caught:
        asyncio.run(invoke())
    assert caught.value is error
    assert client.call_count == attempts
    assert sleep.await_count == attempts - 1
    assert message in caplog.text
    if isinstance(client, AsyncMock):
        assert "Clinical advice retrieval failed" in caplog.messages


def test_rag_backoff_and_recovery(rag_call):
    invoke, client, result = rag_call
    client.side_effect = [TimeoutError(SECRET), ConnectionError(SECRET), result]
    with (
        patch("app.utils.retry.random.uniform", side_effect=[0.05, 0.15]) as jitter,
        patch("asyncio.sleep") as sleep,
    ):
        assert asyncio.run(invoke()) == result
    assert client.call_count == 3
    assert [c.args for c in jitter.call_args_list] == [(0, 0.1), (0, 0.2)]
    assert [c.args for c in sleep.await_args_list] == [(1.05,), (2.15,)]


@pytest.mark.parametrize("during_backoff", [False, True])
def test_rag_cancellation(rag_call, during_backoff):
    invoke, client, _ = rag_call
    cancelled = asyncio.CancelledError(SECRET)
    client.side_effect = TimeoutError(SECRET) if during_backoff else cancelled
    with (
        patch("asyncio.sleep", side_effect=cancelled) as sleep,
        pytest.raises(asyncio.CancelledError) as caught,
    ):
        asyncio.run(invoke())
    assert caught.value is cancelled
    assert client.call_count == 1 and sleep.await_count == int(during_backoff)


def test_legacy_processor_after_exhausted_retries(modules, factory, caplog):
    rag = modules.rag.__new__(modules.rag)
    rag.vector_store = SimpleNamespace(asimilarity_search=AsyncMock(return_value=[]))
    rag.llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=TimeoutError(SECRET)))
    processor = modules.process.ProcessAlerts(factory, rag)
    session = factory.return_value.__aenter__.return_value
    session.get.return_value = None
    session.execute.return_value = Mock()
    session.execute.return_value.scalar_one_or_none.return_value = None
    with patch("asyncio.sleep") as sleep:
        result = asyncio.run(
            processor.process_critical_alert({"patient_id": SECRET}, HR)
        )
    assert result == {"status": "failed", "reason": "timeout", "message": SECRET}
    assert rag.llm.ainvoke.await_count == 3 and sleep.await_count == 2
    session.commit.assert_not_awaited()
    assert "All 3 attempts failed" in caplog.text
    assert "RAG service timeout" in caplog.messages
