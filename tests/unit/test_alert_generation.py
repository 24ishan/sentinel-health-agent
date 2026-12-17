"""Offline D2 contract tests. No engine, vector store or model client is started."""

import asyncio
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest
from httpx import ReadTimeout
from langchain_core.documents import Document
from ollama import ResponseError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession

with patch("dotenv.load_dotenv"):
    from app.backend.services.alert_enrichment import (
        AlertEnrichment,
        GeneratedAdvice,
        PermanentFailure,
        RetryableFailure,
    )
    from app.backend.services.enrichment_store import ClaimedJob, ErrorCode
    from app.backend.services.prompts import ClinicalPrompts

NOW = datetime.now(timezone.utc)
JOB = ClaimedJob(
    1,
    uuid4(),
    NOW,
    "patient-private",
    137,
    "CRITICAL",
    1,
    uuid4(),
    NOW + timedelta(minutes=3),
)
GUIDELINE = "private guideline"
ADVICE = "private synthetic advice"
ERROR = "private exception text"


@pytest.fixture(scope="module")
def rag_class():
    config = SimpleNamespace(
        DATABASE_URL="",
        VECTOR_TABLE_NAME="test",
        MEDICAL_EMBEDDING_MODEL="test",
        LLM_MODEL="test",
        POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        POSTGRES_MEDICAL_HISTORY_TABLE="medical_history",
        POSTGRES_PATIENTS_TABLE="patients",
    )
    with patch("dotenv.load_dotenv"), pytest.MonkeyPatch.context() as isolated:
        isolated.setitem(sys.modules, "app.utils.config", config)
        from app.backend.services.rag_service import MedicalRAG

        yield MedicalRAG


@pytest.fixture
def rag(rag_class):
    backend = rag_class.__new__(rag_class)
    backend.vector_store = SimpleNamespace(
        asimilarity_search=AsyncMock(
            return_value=[
                Document(page_content=GUIDELINE),
                Document(page_content="second"),
            ]
        )
    )
    backend.llm = SimpleNamespace(ainvoke=AsyncMock(return_value=ADVICE))
    return backend


@pytest.fixture
def patient():
    return SimpleNamespace(
        full_name="private name",
        gender="synthetic",
        date_of_birth=date(1992, 5, 23),
        allergies="private allergies",
        current_medications="private medications",
        chronic_conditions="private conditions",
        notes="private notes",
    )


@pytest.fixture
def session(patient):
    instance = MagicMock(spec=AsyncSession)
    instance.__aenter__.return_value = instance
    instance.__aexit__.return_value = False
    instance.execute.return_value = Mock()
    instance.execute.return_value.one_or_none.return_value = patient
    return instance


@pytest.fixture
def service(session, rag):
    return AlertEnrichment(Mock(return_value=session), rag)


@pytest.fixture
def search(rag):
    return rag.vector_store.asimilarity_search


@pytest.fixture
def infer(rag):
    return rag.llm.ainvoke


def test_patient_aware_read_only_generation(service, session, patient, search, infer):
    async def retrieve(query, k):
        session.__aexit__.assert_awaited_once_with(None, None, None)
        # No subsequent reads of the session's original result.
        patient.notes = "changed after context load"
        return search.return_value

    async def invoke(prompt):
        session.__aexit__.assert_awaited_once_with(None, None, None)
        return ADVICE

    search.side_effect = retrieve
    infer.side_effect = invoke
    outcome = asyncio.run(service.generate(JOB))
    assert outcome == GeneratedAdvice(ADVICE)
    assert ADVICE not in repr(outcome)
    search.assert_awaited_once_with(
        "Clinical guidelines for heart rate of 137 BPM", k=2
    )
    infer.assert_awaited_once_with(
        ClinicalPrompts.get_enriched_advice_prompt(
            context=GUIDELINE + "\nsecond",
            heart_rate=137,
            patient_name="private name",
            gender="synthetic",
            dob="1992-05-23",
            allergies="private allergies",
            current_medications="private medications",
            chronic_conditions="private conditions",
            notes="private notes",
        )
    )
    session.execute.assert_awaited_once()
    query = session.execute.await_args.args[0]
    assert query.is_select
    assert "LEFT OUTER JOIN medical_history" in str(query)
    assert "clinical_alerts" not in str(query)
    assert JOB.patient_id in query.compile().params.values()
    assert [call[0] for call in session.method_calls] == ["execute"]


def test_success_does_not_log_sensitive_inputs_or_advice(service, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    result = asyncio.run(service.generate(JOB))
    assert result == GeneratedAdvice(ADVICE)
    output = capsys.readouterr()
    assert "private" not in caplog.text + output.out + output.err + repr(result)


def test_each_attempt_reads_current_context(rag, session, patient, infer):
    other = MagicMock(spec=AsyncSession)
    other.__aenter__.return_value = other
    other.execute.return_value = Mock()
    updated = SimpleNamespace(**vars(patient))
    updated.notes = "updated notes"
    other.execute.return_value.one_or_none.return_value = updated
    factory = Mock(side_effect=[session, other])
    service = AlertEnrichment(factory, rag)
    for _ in range(2):
        assert asyncio.run(service.generate(JOB)) == GeneratedAdvice(ADVICE)
    assert factory.call_count == infer.await_count == 2
    assert "private notes" in infer.await_args_list[0].args[0]
    assert "updated notes" in infer.await_args_list[1].args[0]
    other.__aexit__.assert_awaited_once()


def test_missing_patient(service, session, search, infer):
    session.execute.return_value.one_or_none.return_value = None
    assert asyncio.run(service.generate(JOB)) == PermanentFailure(
        ErrorCode.PATIENT_MISSING
    )
    session.__aexit__.assert_awaited_once()
    search.assert_not_awaited()
    infer.assert_not_awaited()


@pytest.mark.parametrize("missing", [None, "", "  "])
def test_history_unknown(service, patient, missing, infer):
    patient.allergies = patient.current_medications = missing
    patient.chronic_conditions = patient.notes = missing
    patient.gender = patient.date_of_birth = None
    assert asyncio.run(service.generate(JOB)) == GeneratedAdvice(ADVICE)
    prompt = infer.await_args.args[0]
    for label in (
        "Gender",
        "Date of Birth",
        "Allergies",
        "Current Medications",
        "Chronic Conditions",
        "Clinical Notes",
    ):
        assert f"{label}: Unknown" in prompt
    assert "None" not in prompt


@pytest.mark.parametrize(
    "stage,error,code",
    [
        ("open", OSError(ERROR), ErrorCode.CONTEXT_UNAVAILABLE),
        ("query", SQLAlchemyError(ERROR), ErrorCode.CONTEXT_UNAVAILABLE),
        ("close", SQLAlchemyError(ERROR), ErrorCode.CONTEXT_UNAVAILABLE),
        ("query", PoolTimeout(ERROR), ErrorCode.TIMEOUT),
        ("search", ConnectionError(ERROR), ErrorCode.RETRIEVAL_FAILED),
        ("search", SQLAlchemyError(ERROR), ErrorCode.RETRIEVAL_FAILED),
        ("search", TimeoutError(ERROR), ErrorCode.TIMEOUT),
        ("infer", ResponseError(ERROR), ErrorCode.INFERENCE_FAILED),
        ("infer", RuntimeError(ERROR), ErrorCode.INFERENCE_FAILED),
        ("infer", ReadTimeout(ERROR), ErrorCode.TIMEOUT),
    ],
)
def test_sanitized_failures(
    service, session, search, infer, stage, error, code, caplog, capsys
):
    caplog.set_level(logging.DEBUG)
    operations = {
        "open": session.__aenter__,
        "query": session.execute,
        "close": session.__aexit__,
        "search": search,
        "infer": infer,
    }
    operations[stage].side_effect = error
    result = asyncio.run(service.generate(JOB))
    assert result == RetryableFailure(code)
    assert search.await_count == int(stage in ("search", "infer"))
    assert infer.await_count == int(stage == "infer")
    if stage != "open":
        session.__aexit__.assert_awaited_once()
    output = capsys.readouterr()
    assert "private" not in caplog.text + output.out + output.err + repr(result)


@pytest.mark.parametrize("docs", [None, [], [Document(page_content="  \n ")]])
def test_missing_guidelines_prevent_inference(service, search, infer, docs):
    search.return_value = docs
    result = asyncio.run(service.generate(JOB))
    assert result == RetryableFailure(ErrorCode.RETRIEVAL_FAILED)
    infer.assert_not_awaited()


@pytest.mark.parametrize(
    "response",
    [None, 42, [], {"text": ADVICE}, b"bytes", "", "\t \n", "bad\0text", "\ud800"],
)
def test_invalid_advice(service, infer, response):
    infer.return_value = response
    result = asyncio.run(service.generate(JOB))
    assert result == RetryableFailure(ErrorCode.INVALID_ADVICE)
    infer.assert_awaited_once()


@pytest.mark.parametrize("stage", ["query", "search", "infer"])
def test_cancellation_propagates(service, session, search, infer, stage):
    async def scenario():
        entered = asyncio.Event()

        async def block(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        operation = {"query": session.execute, "search": search, "infer": infer}[stage]
        operation.side_effect = block
        task = asyncio.create_task(service.generate(JOB))
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    session.__aexit__.assert_awaited_once()
    assert search.await_count == int(stage != "query")
    assert infer.await_count == int(stage == "infer")


def test_programming_error_propagates(service, search, infer):
    search.side_effect = TypeError("wrong method signature")
    with pytest.raises(TypeError):
        asyncio.run(service.generate(JOB))
    infer.assert_not_awaited()


def test_legacy_no_documents_response(rag, search, infer):
    search.return_value = []
    assert asyncio.run(rag.get_clinical_advice(137)) == (
        "No clinical guidelines found for this heart rate."
    )
    infer.assert_not_awaited()


def test_legacy_prompt_and_retries(rag, search, infer):
    infer.side_effect = [ConnectionError("offline"), TimeoutError("offline"), ADVICE]
    with patch("app.utils.retry.asyncio.sleep", new_callable=AsyncMock) as sleep:
        assert asyncio.run(rag.get_clinical_advice(137)) == ADVICE
    assert sleep.await_count == 2
    assert infer.await_count == 3
    search.assert_awaited_once_with(
        "Clinical guidelines for heart rate of 137 BPM", k=2
    )
    expected = ClinicalPrompts.get_clinical_advice_prompt(GUIDELINE + "\nsecond", 137)
    assert all(call.args == (expected,) for call in infer.await_args_list)
