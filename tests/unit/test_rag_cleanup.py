"""Offline MedicalRAG shutdown tests."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from langchain_postgres import PGEngine


@pytest.fixture(scope="module")
def rag_class():
    config = SimpleNamespace(
        DATABASE_URL="",
        VECTOR_TABLE_NAME="test",
        MEDICAL_EMBEDDING_MODEL="test",
        LLM_MODEL="test",
    )
    with (
        patch("dotenv.load_dotenv"),
        patch.dict(sys.modules, {"app.utils.config": config}),
    ):
        from app.backend.services.rag_service import MedicalRAG

        yield MedicalRAG


def test_close_awaits_pgengine(rag_class):
    # Skip construction of the database pool and Ollama clients.
    rag = rag_class.__new__(rag_class)
    rag.engine = Mock(spec_set=PGEngine)

    asyncio.run(rag.close())

    rag.engine.close.assert_awaited_once_with()


def test_close_without_engine(rag_class):
    rag = rag_class.__new__(rag_class)
    rag.engine = None

    assert asyncio.run(rag.close()) is None


def test_initialization_failure_is_sanitized_and_retryable(rag_class, caplog):
    rag = rag_class.__new__(rag_class)
    rag.engine = Mock(spec_set=PGEngine)
    rag.embeddings = Mock()
    rag.is_initialized = False
    store = Mock()
    create = AsyncMock(
        side_effect=[ConnectionError("private connection detail"), store]
    )
    with patch("app.backend.services.rag_service.PGVectorStore.create", create):
        with pytest.raises(RuntimeError, match="Vector store initialization failed"):
            asyncio.run(rag.initialize())
        assert not rag.is_initialized
        asyncio.run(rag.initialize())
    assert rag.vector_store is store and rag.is_initialized
    assert "private" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
