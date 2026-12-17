"""Offline MedicalRAG shutdown tests."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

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
