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


DATABASE_KEYS = (
    "POSTGRES_HOST",
    "POSTGRES_USER_NAME",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "POSTGRES_CLINICAL_ALERTS_TABLE",
)
AI_KEYS = ("VECTOR_TABLE_NAME", "OLLAMA_HOST", "MEDICAL_EMBEDDING_MODEL", "LLM_MODEL")
KAFKA_KEYS = ("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_CONSUMER_TOPIC")


@pytest.mark.parametrize("name", DATABASE_KEYS)
def test_missing_database_setting(name):
    env = dict.fromkeys(DATABASE_KEYS, "synthetic")
    del env[name]
    with patch("os.getenv", side_effect=env.get), pytest.raises(ValueError, match=name):
        load("app.utils.config")


def test_database_models_and_kafka_without_ai(monkeypatch):
    env = dict.fromkeys(DATABASE_KEYS, "synthetic")
    with (
        patch("dotenv.load_dotenv"),
        patch("os.getenv", side_effect=env.get),
        patch("sqlalchemy.ext.asyncio.create_async_engine") as engine,
    ):
        config = load("app.utils.config")
        monkeypatch.setitem(sys.modules, "app.utils.config", config)
        db = load("app.backend.database")
        db.validate_database_url()
        engine.assert_called_once()
        models = load("app.backend.models")
        assert models.Patient.__tablename__ == "patients"
        assert models.MedicalHistory.__tablename__ == "medical_history"
        assert models.ClinicalAlert.__tablename__ == "synthetic"
        assert config.POSTGRES_PORT == "5432"
        for name in KAFKA_KEYS + AI_KEYS:
            with pytest.raises(ValueError, match=name):
                getattr(config, name)
        env.update(dict.fromkeys(KAFKA_KEYS, "offline"))
        assert config.KAFKA_BOOTSTRAP_SERVERS == "offline"
        assert config.KAFKA_CONSUMER_TOPIC == "offline"
        with pytest.raises(RuntimeError, match="OLLAMA_HOST"):
            db.validate_env_vars()


@pytest.mark.parametrize("name", AI_KEYS)
def test_worker_requires_ai_before_rag_construction(monkeypatch, name):
    env = dict.fromkeys(DATABASE_KEYS + AI_KEYS, "synthetic")
    env[name] = ""
    with patch("dotenv.load_dotenv"), patch("os.getenv", side_effect=env.get):
        monkeypatch.setitem(sys.modules, "app.utils.config", load("app.utils.config"))
        rag = Mock()
        monkeypatch.setitem(sys.modules, "app.backend.services.rag_service", rag)
        entry = load("app.backend.enrichment_worker")
        with pytest.raises(ValueError, match=name):
            entry._rag()
        rag.MedicalRAG.assert_not_called()


def test_worker_without_kafka_and_legacy_settings(monkeypatch):
    def install(name, module):
        monkeypatch.setitem(sys.modules, name, module)

    env = dict.fromkeys(DATABASE_KEYS + AI_KEYS, "synthetic")
    with (
        patch("dotenv.load_dotenv"),
        patch("os.getenv", side_effect=env.get),
        patch("sqlalchemy.ext.asyncio.create_async_engine"),
    ):
        install("app.utils.config", load("app.utils.config"))
        db = load("app.backend.database")
        install("app.backend.database", db)
        entry = load("app.backend.enrichment_worker")
        assert entry._database() == (db.AsyncSessionLocal, db.engine)
        # Import RAG configuration but never construct its real clients.
        rag_module = load("app.backend.services.rag_service")
        rag = Mock()
        rag_module.MedicalRAG = Mock(return_value=rag)
        install("app.backend.services.rag_service", rag_module)
        assert entry._rag() is rag

        processor = Mock()
        install(
            "app.backend.services.process_alerts",
            SimpleNamespace(ProcessAlerts=processor),
        )
        for name in KAFKA_KEYS:
            with pytest.raises(ValueError, match=name):
                load("app.backend.services.kafka_consumer")
            with pytest.raises(RuntimeError, match=name):
                db.validate_env_vars()
            env[name] = "offline"

        legacy = load("app.backend.services.kafka_consumer")
        assert legacy.KAFKA_BOOTSTRAP_SERVERS == "offline"
        assert legacy.KAFKA_CONSUMER_TOPIC == "offline"


@pytest.mark.parametrize("missing", [None, *KAFKA_KEYS])
def test_ingestion_requires_only_database_and_kafka(monkeypatch, missing):
    env = dict.fromkeys(DATABASE_KEYS + KAFKA_KEYS, "synthetic")
    if missing:
        del env[missing]
    for name in (
        "fastapi",
        "ollama",
        "app.backend.services.rag_service",
        "app.backend.services.kafka_consumer",
        "app.backend.enrichment_worker",
    ):
        monkeypatch.setitem(sys.modules, name, None)

    with (
        patch("dotenv.load_dotenv"),
        patch("os.getenv", side_effect=env.get),
        patch("sqlalchemy.ext.asyncio.create_async_engine") as engine,
    ):
        entry = load("app.backend.ingestion_worker")
        monkeypatch.setitem(sys.modules, "app.utils.config", load("app.utils.config"))
        database = load("app.backend.database")
        monkeypatch.setitem(sys.modules, "app.backend.database", database)
        engine.return_value.dispose = AsyncMock()
        stop = asyncio.Event()

        def create(*args, **kwargs):
            stop.set()
            return SimpleNamespace(is_quiescent=True)

        entry.KafkaDeliveryCoordinator = Mock(side_effect=create)
        if missing:
            with pytest.raises(entry.IngestionError):
                asyncio.run(entry.run_worker(stop))
            entry.KafkaDeliveryCoordinator.assert_not_called()
        else:
            asyncio.run(entry.run_worker(stop))
            entry.KafkaDeliveryCoordinator.assert_called_once_with(
                database.AsyncSessionLocal,
                bootstrap_servers="synthetic",
                topic="synthetic",
            )
            engine.return_value.dispose.assert_awaited_once()
