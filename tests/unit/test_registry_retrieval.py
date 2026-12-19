"""Compile the reader's actual statement and supply synthetic result rows offline."""

import asyncio
import re
from dataclasses import FrozenInstanceError, asdict, replace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

from app.vector_db.registry_ingestion import EmbeddingIdentity
from app.vector_db.registry_retrieval import RegistryRetrieval, RetrievedChunk

IDENTITY = EmbeddingIdentity("synthetic", "reader:v1", "a" * 64, 768)
VECTOR = [0.125] * 768


@pytest.fixture
def sessions():
    factory = MagicMock()
    session = factory.return_value.__aenter__.return_value
    session.execute = AsyncMock(return_value=Mock())
    session.execute.return_value.mappings.return_value = []
    return factory


@pytest.mark.parametrize("limit", [False, True, 0, -1, 33, 1.0, "5", None])
def test_limit_before_session(sessions, limit):
    with pytest.raises(ValueError):
        asyncio.run(RegistryRetrieval(sessions).search(VECTOR, IDENTITY, limit))
    sessions.assert_not_called()


@pytest.mark.parametrize(
    "vector",
    [
        None,
        VECTOR[:-1],
        VECTOR + [1],
        [True] * 768,
        ["1"] * 768,
        [0] * 768,
        [1e-60] * 768,
        [1e50] * 768,
        [float("inf")] * 768,
        [float("nan")] * 768,
    ],
)
def test_vector_before_session(sessions, vector):
    with pytest.raises((TypeError, ValueError)):
        asyncio.run(RegistryRetrieval(sessions).search(vector, IDENTITY))
    sessions.assert_not_called()


@pytest.mark.parametrize(
    "identity",
    [
        None,
        replace(IDENTITY, provider=1),
        replace(IDENTITY, provider=" "),
        replace(IDENTITY, provider="bad\x00"),
        replace(IDENTITY, model_name=None),
        replace(IDENTITY, model_name=""),
        replace(IDENTITY, model_name="bad\ud800"),
        replace(IDENTITY, model_sha256="A" * 64),
        replace(IDENTITY, model_sha256="a" * 63),
        replace(IDENTITY, model_sha256="z" * 64),
        replace(IDENTITY, dimension=512),
        replace(IDENTITY, dimension=768.0),
        replace(IDENTITY, dimension=True),
    ],
)
def test_identity_before_session(sessions, identity):
    with pytest.raises((TypeError, ValueError)):
        asyncio.run(RegistryRetrieval(sessions).search(VECTOR, identity))
    sessions.assert_not_called()


def test_statement(sessions):
    assert asyncio.run(RegistryRetrieval(sessions).search(VECTOR, IDENTITY)) == ()
    sessions.assert_called_once_with()
    session = sessions.return_value.__aenter__.return_value
    session.execute.assert_awaited_once()
    statement = session.execute.await_args.args[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split()).replace("public.knowledge_", "")
    params = compiled.params
    assert statement.is_select
    assert sql.startswith(
        "SELECT l2_normalize(chunks.embedding) <=> "
        "l2_normalize(CAST(%(query_vector)s AS VECTOR(768))) AS cosine_distance"
    )
    assert params["query_vector"] == tuple(VECTOR)
    vector_type = compiled.binds["query_vector"].type
    assert isinstance(vector_type, Vector) and vector_type.dim == 768
    assert [c.key for c in statement.selected_columns] == list(
        RetrievedChunk.__dataclass_fields__
    )
    assert sql.split(" FROM ")[1].split(" WHERE ")[0] == (
        "documents JOIN indexes ON indexes.id = documents.active_index_id "
        "AND indexes.document_id = documents.id "
        "JOIN revisions ON revisions.id = indexes.revision_id "
        "AND revisions.document_id = documents.id "
        "JOIN chunks ON chunks.index_id = indexes.id"
    )
    where, order = sql.split(" WHERE ")[1].split(" ORDER BY ")
    status, *predicates = where.split(" AND ")
    assert status == "indexes.status = %(status_1)s"
    assert params["status_1"] == "READY"
    expected = {
        "embedding_provider": IDENTITY.provider,
        "model_name": IDENTITY.model_name,
        "model_sha256": IDENTITY.model_sha256,
        "dimension": 768,
    }
    for predicate in predicates:
        match = re.fullmatch(
            r"\(CAST\(indexes.configuration AS JSONB\)\)\[%\((\w+)\)s\]"
            r" = %\((\w+)\)s::JSONB",
            predicate,
        )
        assert match
        key, value = match.groups()
        assert params[value] == expected.pop(params[key])
        assert isinstance(compiled.binds[value].type, postgresql.JSONB)
    assert not expected
    assert order == (
        "cosine_distance ASC, documents.id, indexes.id, chunks.ordinal LIMIT %(param_5)s"
    )
    assert params["param_5"] == 5
    assert not any(s in sql for s in ("FOR UPDATE", "FOR SHARE", "legacy", "langchain"))
    assert [c[0] for c in session.method_calls] == ["execute"]


@pytest.mark.parametrize("limit", [1, 32])
def test_mapping_and_order(sessions, limit):
    session = sessions.return_value.__aenter__.return_value
    first = RetrievedChunk(
        cosine_distance=0.125,
        document_id=uuid4(),
        display_name="Current display",
        publication_generation=7,
        revision_id=uuid4(),
        content_sha256="b" * 64,
        source_name="original.pdf",
        index_id=uuid4(),
        config_sha256="c" * 64,
        ordinal=3,
        page_number=2,
        start_offset=10,
        end_offset=15,
        content="first",
    )
    second = replace(first, cosine_distance=1.25, ordinal=1, content="other")
    expected = (first, second)[:limit]
    session.execute.return_value.mappings.return_value = map(asdict, expected)
    hits = asyncio.run(RegistryRetrieval(sessions).search(VECTOR, IDENTITY, limit))
    assert hits == expected
    with pytest.raises(FrozenInstanceError):
        hits[0].ordinal = 99
    compiled = session.execute.await_args.args[0].compile(dialect=postgresql.dialect())
    assert compiled.params["param_5"] == limit


@pytest.mark.parametrize(
    "error", [OperationalError("query", {}, Exception()), asyncio.CancelledError()]
)
def test_failure_propagates_without_retry(sessions, error):
    session = sessions.return_value.__aenter__.return_value
    session.execute.side_effect = error
    with pytest.raises(type(error)) as caught:
        asyncio.run(RegistryRetrieval(sessions).search(VECTOR, IDENTITY))
    assert caught.value is error
    sessions.assert_called_once_with()
    session.execute.assert_awaited_once()
    sessions.return_value.__aexit__.assert_awaited_once()
