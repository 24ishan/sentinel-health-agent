"""Application configuration from environment variables."""

import os
from typing import Optional


def _get_env(key: str, default: Optional[str] = None, required: bool = True) -> str:
    """
    Get environment variable with validation.

    Args:
        key: Environment variable name
        default: Default value if not set
        required: If True, raise error if not set

    Returns:
        Environment variable value

    Raises:
        ValueError: If required variable not set
    """
    value = os.getenv(key, default)
    if required and not value:
        raise ValueError(f"Required environment variable '{key}' not set")
    return value


# Database Configuration
POSTGRES_HOST = _get_env("POSTGRES_HOST", required=True)
POSTGRES_PORT = _get_env("POSTGRES_PORT", "5432", required=False)
POSTGRES_USER_NAME = _get_env("POSTGRES_USER_NAME", required=True)
POSTGRES_PASSWORD = _get_env("POSTGRES_PASSWORD", required=True)
POSTGRES_DB = _get_env("POSTGRES_DB", required=True)
POSTGRES_CLINICAL_ALERTS_TABLE = _get_env(
    "POSTGRES_CLINICAL_ALERTS_TABLE", required=True
)
POSTGRES_PATIENTS_TABLE = _get_env(
    "POSTGRES_PATIENTS_TABLE", default="patients", required=False
)
POSTGRES_MEDICAL_HISTORY_TABLE = _get_env(
    "POSTGRES_MEDICAL_HISTORY_TABLE", default="medical_history", required=False
)

# Construct DATABASE_URL
DATABASE_URL = (
    f"postgresql+asyncpg://"
    f"{POSTGRES_USER_NAME}:{POSTGRES_PASSWORD}@"
    f"{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
)


_KAFKA_SETTINGS = ("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_CONSUMER_TOPIC")
_AI_SETTINGS = (
    "VECTOR_TABLE_NAME",
    "OLLAMA_HOST",
    "MEDICAL_EMBEDDING_MODEL",
    "LLM_MODEL",
)


def __getattr__(name: str) -> str:
    """Require Kafka and AI settings only when a caller requests them."""
    if name in _KAFKA_SETTINGS or name in _AI_SETTINGS:
        return _get_env(name)
    raise AttributeError(name)


def validate_enrichment_settings() -> None:
    """Check the full worker contract, including the host read by Ollama clients."""
    for name in _AI_SETTINGS:
        _get_env(name)


NO_PROXY = _get_env("NO_PROXY", default="localhost,127.0.0.1", required=False)
LOG_LEVEL = _get_env("LOG_LEVEL", default="INFO", required=False)
