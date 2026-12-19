"""Invalid reservation requests must fail before a database session opens."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.vector_db.document_preparation import (
    PreparationConfig,
    PreparedChunk,
    PreparedDocument,
)
from app.vector_db.registry_contracts import IndexConfiguration, IndexStatus
from app.vector_db.registry_reservations import RegistryReservations, ReservationStatus

CONFIG = IndexConfiguration(
    preparation=PreparationConfig(),
    parser_name="synthetic",
    parser_version="1",
    embedding_provider="synthetic",
    model_name="test",
    model_sha256="b" * 64,
)
CHUNK = PreparedChunk(0, 1, 0, 4, "text")
PDF = PreparedDocument("original.pdf", "a" * 64, CONFIG.preparation, 1, (CHUNK,))


@pytest.mark.parametrize("key", ["lease_seconds", "max_attempts"])
@pytest.mark.parametrize("invalid", [0, -1, True, 1.5, 2**31])
def test_invalid_settings(key, invalid):
    with pytest.raises(ValueError):
        RegistryReservations(Mock(), **{key: invalid})


@pytest.mark.parametrize(
    "change",
    [
        {"config": PreparationConfig(chunk_overlap=20)},
        {"content_sha256": "invalid"},
        {"source_name": "tmp/source.pdf"},
        {"page_count": 0},
        {"page_count": True},
        {"page_count": 2**31},
        {"chunks": ()},
        {"chunks": (CHUNK, CHUNK)},
        {"chunks": (replace(CHUNK, page_number=2),)},
        {"chunks": (replace(CHUNK, end=5),)},
        {"chunks": (replace(CHUNK, text="    "),)},
    ],
)
def test_invalid_preparation(change):
    factory = Mock()
    with pytest.raises(ValueError):
        asyncio.run(
            RegistryReservations(factory).reserve(
                uuid4(), replace(PDF, **change), CONFIG
            )
        )
    factory.begin.assert_not_called()


def test_require_explicit_identity_and_boolean_retry():
    factory = Mock()
    service = RegistryReservations(factory)
    with pytest.raises(TypeError):
        asyncio.run(service.reserve(PDF.source_name, PDF, CONFIG))
    with pytest.raises(TypeError):
        asyncio.run(service.reserve(uuid4(), PDF, CONFIG, retry="false"))
    factory.begin.assert_not_called()


def test_conflicting_config_after_fingerprint_lookup():
    # Simulate a digest collision without bypassing the database hash constraint.
    current = SimpleNamespace(
        id=uuid4(),
        configuration=replace(CONFIG, model_name="other").canonical_json(),
        expected_pages=PDF.page_count,
        expected_chunks=len(PDF.chunks),
        status=IndexStatus.READY,
    )
    document = SimpleNamespace(active_index_id=current.id)
    status = RegistryReservations(Mock())._classify(
        current,
        document,
        PDF,
        CONFIG.canonical_json(),
        True,
        datetime.now(timezone.utc),
    )
    assert status == ReservationStatus.CONFLICT
