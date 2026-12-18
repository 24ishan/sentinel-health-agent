"""Preflight validation must not open a transaction or call a model."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from itertools import repeat
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.vector_db.document_preparation import (
    PreparationConfig,
    PreparedChunk,
    PreparedDocument,
)
from app.vector_db.registry_contracts import IndexConfiguration
from app.vector_db.registry_reservations import IndexLease
from app.vector_db.registry_staging import ChunkConflict, RegistryStaging, StagingTarget

CONFIG = IndexConfiguration(
    preparation=PreparationConfig(),
    parser_name="fixture",
    parser_version="1",
    embedding_provider="synthetic",
    model_name="example",
    model_sha256="a" * 64,
)
CHUNK = PreparedChunk(0, 1, 0, 4, "text")
PDF = PreparedDocument("source.pdf", "b" * 64, CONFIG.preparation, 1, (CHUNK,))
VECTOR = [0.1] * 768


@pytest.fixture
def target():
    lease = IndexLease(uuid4(), 1, 0, datetime.now(timezone.utc), uuid4())
    return StagingTarget(uuid4(), uuid4(), lease, PDF, CONFIG)


@pytest.fixture
def store():
    factory = Mock()
    yield RegistryStaging(factory)
    factory.begin.assert_not_called()


@pytest.mark.parametrize("seconds", [0, -1, 2**31, True, 0.5])
def test_lease_policy(seconds):
    with pytest.raises(ValueError):
        RegistryStaging(Mock(), lease_seconds=seconds)


@pytest.mark.parametrize(
    "change",
    [
        {"content_sha256": "bad"},
        {"config": PreparationConfig(chunk_overlap=0)},
        {"page_count": 0},
        {"chunks": ()},
        {"chunks": (replace(CHUNK, ordinal=1),)},
        {"chunks": (replace(CHUNK, end=3),)},
        {"chunks": (replace(CHUNK, page_number=2),)},
    ],
)
def test_invalid_target(target, change):
    with pytest.raises(ValueError):
        replace(target, prepared=replace(PDF, **change))


@pytest.mark.parametrize(
    "value",
    [0, 1e-50, float("nan"), float("inf"), float("-inf"), 1e40, True, "1", None],
)
def test_bad_coordinate_even_after_rounding(store, target, value):
    with pytest.raises(ValueError):
        asyncio.run(store.store_batch(target, [(CHUNK, [value] + [0.0] * 767)]))


@pytest.mark.parametrize("vector", [[], VECTOR[:-1], VECTOR + [1.0], repeat(1.0)])
def test_dimension(store, target, vector):
    with pytest.raises(ValueError):
        asyncio.run(store.store_batch(target, [(CHUNK, vector)]))


def test_batch_size(store, target):
    for batch in ([], repeat((CHUNK, VECTOR))):
        with pytest.raises(ValueError):
            asyncio.run(store.store_batch(target, batch))


@pytest.mark.parametrize(
    "change",
    [
        {"text": "next"},
        {"ordinal": -1},
        {"ordinal": 1},
        {"start": 1, "end": 5},
        {"page_number": 2},
    ],
)
def test_manifest_conflict(store, target, change):
    with pytest.raises(ChunkConflict):
        asyncio.run(
            store.store_batch(
                target, [(CHUNK, VECTOR), (replace(CHUNK, **change), VECTOR)]
            )
        )


def test_conflicting_vectors_in_one_batch(store, target):
    with pytest.raises(ChunkConflict):
        asyncio.run(store.store_batch(target, [(CHUNK, VECTOR), (CHUNK, [1.0] * 768)]))
