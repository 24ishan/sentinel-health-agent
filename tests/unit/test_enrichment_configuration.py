"""Load startup modules with synthetic settings and no application resources."""

import asyncio
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    path = ROOT.joinpath(*name.split(".")).with_suffix(".py")
    spec = spec_from_file_location(name, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_worker_without_kafka_and_legacy_startup(monkeypatch):
    def install(name, module):
        monkeypatch.setitem(sys.modules, name, module)

    env = {
        key: "synthetic"
        for key in (
            "POSTGRES_HOST",
            "POSTGRES_USER_NAME",
            "POSTGRES_PASSWORD",
            "POSTGRES_DB",
            "POSTGRES_CLINICAL_ALERTS_TABLE",
            "VECTOR_TABLE_NAME",
            "OLLAMA_HOST",
            "MEDICAL_EMBEDDING_MODEL",
            "LLM_MODEL",
        )
    }
    with (
        patch("dotenv.load_dotenv"),
        patch("os.getenv", side_effect=env.get),
        patch("sqlalchemy.ext.asyncio.create_async_engine") as engine,
        patch("fastapi.FastAPI") as api,
    ):
        install("app.utils.config", load("app.utils.config"))
        db = load("app.backend.database")
        install("app.backend.database", db)
        entry = load("app.backend.enrichment_worker")
        assert entry._database() == (db.AsyncSessionLocal, db.engine)
        # Import RAG configuration but never construct its real clients.
        rag_module = load("app.backend.services.rag_service")
        rag = SimpleNamespace(initialize=AsyncMock(), close=AsyncMock())
        rag_module.MedicalRAG = Mock(return_value=rag)
        install("app.backend.services.rag_service", rag_module)
        assert entry._rag() is rag

        processor = Mock()
        install(
            "app.backend.services.process_alerts",
            SimpleNamespace(ProcessAlerts=processor),
        )
        for name in ("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_CONSUMER_TOPIC"):
            with pytest.raises(ValueError, match=name):
                load("app.backend.services.kafka_consumer")
            with pytest.raises(RuntimeError, match=name):
                db.validate_env_vars()
            env[name] = "offline"

        legacy = load("app.backend.services.kafka_consumer")
        assert legacy.KAFKA_BOOTSTRAP_SERVERS == "offline"
        assert legacy.KAFKA_CONSUMER_TOPIC == "offline"
        consumer = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        legacy.KafkaConsumerService = Mock(return_value=consumer)
        install("app.backend.services.kafka_consumer", legacy)
        routers = SimpleNamespace(core=Mock(), patients=Mock(), chatbot=Mock())
        install("app.backend.routers", routers)
        engine.return_value.dispose = AsyncMock()
        with patch.object(
            db, "validate_env_vars", wraps=db.validate_env_vars
        ) as validate:
            main = load("app.backend.main")
            validate.assert_called_once_with()
        assert api.call_args.kwargs["lifespan"] is main.lifespan
        consumer.start.assert_not_awaited()

        async def scenario():
            async with main.lifespan(api.return_value):
                rag.initialize.assert_awaited_once()
                processor.assert_called_once_with(db.AsyncSessionLocal, rag)
                legacy.KafkaConsumerService.assert_called_once_with(
                    processor.return_value
                )
                consumer.start.assert_awaited_once()

        asyncio.run(scenario())
        consumer.stop.assert_awaited_once()
        rag.close.assert_awaited_once()
        engine.return_value.dispose.assert_awaited_once()
