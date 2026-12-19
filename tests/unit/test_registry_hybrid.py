"""Offline SQL and mapping checks. PostgreSQL computes the actual ranks."""

import asyncio
import re
from dataclasses import FrozenInstanceError, asdict, replace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from app.vector_db.registry_hybrid import HybridHit, RegistryHybridRetrieval
from app.vector_db.registry_ingestion import EmbeddingIdentity
from app.vector_db.registry_retrieval import RetrievedChunk

IDENTITY = EmbeddingIdentity("synthetic", "reader:v1", "a" * 64, 768)
VECTOR = [0.125] * 768
QUERY = "  HbA1c & ' | ! (β-2) --  "


@pytest.fixture
def sessions():
    factory = MagicMock()
    session = factory.return_value.__aenter__.return_value
    session.execute = AsyncMock(return_value=Mock())
    session.execute.return_value.mappings.return_value = []
    return factory


def search(sessions, **kwargs):
    args = dict(query=QUERY, query_vector=VECTOR, identity=IDENTITY)
    return asyncio.run(RegistryHybridRetrieval(sessions).search(**(args | kwargs)))


@pytest.mark.parametrize("query", [None, 1, "", " \t", "a\x00b", "\ud800", "a" * 4097])
def test_query_before_session(sessions, query):
    with pytest.raises(ValueError):
        search(sessions, query=query)
    sessions.assert_not_called()


@pytest.mark.parametrize("limit", [True, False, 0, 33, 1.0, "5", None])
def test_limit_before_session(sessions, limit):
    with pytest.raises(ValueError):
        search(sessions, limit=limit)
    sessions.assert_not_called()


@pytest.mark.parametrize(
    "vector",
    [[], VECTOR + [0], [0] * 768, [True] * 768, [float("nan")] * 768, [1e-50] * 768],
)
def test_vector_before_session(sessions, vector):
    with pytest.raises((ValueError, TypeError)):
        search(sessions, query_vector=vector)
    sessions.assert_not_called()


@pytest.mark.parametrize(
    "identity",
    [
        None,
        replace(IDENTITY, provider=" "),
        replace(IDENTITY, model_name="\x00"),
        replace(IDENTITY, model_sha256="A" * 64),
        replace(IDENTITY, dimension=768.0),
    ],
)
def test_identity_before_session(sessions, identity):
    with pytest.raises((TypeError, ValueError)):
        search(sessions, identity=identity)
    sessions.assert_not_called()


@pytest.mark.parametrize("options", [{}, {"limit": 1}, {"limit": 32}])
def test_statement_and_empty_tuple(sessions, options):
    assert search(sessions, **options) == ()
    sessions.assert_called_once_with()
    session = sessions.return_value.__aenter__.return_value
    session.execute.assert_awaited_once()
    assert [call[0] for call in session.method_calls] == ["execute"]
    statement = session.execute.await_args.args[0]
    assert statement.is_select
    assert list(statement.selected_columns.keys()) == [
        *RetrievedChunk.__dataclass_fields__,
        "fusion_score",
        "dense_rank",
        "lexical_rank",
    ]
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split()).replace("public.knowledge_", "")
    params = compiled.params
    assert QUERY not in sql and params["query_text"] == QUERY
    assert params["query_vector"] == tuple(VECTOR)
    vector = compiled.binds["query_vector"].type
    assert isinstance(vector, Vector) and vector.dim == 768
    assert sql.startswith(
        "WITH eligible AS (SELECT l2_normalize(chunks.embedding) <=> "
        "l2_normalize(CAST(%(query_vector)s AS VECTOR(768))) AS cosine_distance"
    )
    assert (
        "FROM documents JOIN indexes ON indexes.id = documents.active_index_id "
        "AND indexes.document_id = documents.id JOIN revisions ON "
        "revisions.id = indexes.revision_id AND revisions.document_id = documents.id "
        "JOIN chunks ON chunks.index_id = indexes.id WHERE indexes.status = %(status_1)s"
    ) in sql
    assert params["status_1"] == "READY"
    for key, value in {
        "embedding_provider": IDENTITY.provider,
        "model_name": IDENTITY.model_name,
        "model_sha256": IDENTITY.model_sha256,
        "dimension": 768,
    }.items():
        param = next(k for k, v in params.items() if v == key)
        assert (
            f"(CAST(indexes.configuration AS JSONB))[%({param})s] = %({key})s::JSONB"
        ) in sql
        assert params[key] == value
        assert isinstance(compiled.binds[key].type, postgresql.JSONB)
    assert not any(s in sql for s in ("FOR UPDATE", "FOR SHARE", "legacy", "langchain"))

    ties = "eligible.document_id, eligible.index_id, eligible.ordinal"
    text = "to_tsvector('pg_catalog.simple'::regconfig, eligible.content)"
    terms = "plainto_tsquery('pg_catalog.simple'::regconfig, %(query_text)s)"
    for name, metric, predicate in [
        ("dense", "eligible.cosine_distance ASC", ""),
        ("lexical", f"ts_rank_cd({text}, {terms}) DESC", f" WHERE {text} @@ {terms}"),
    ]:
        order = f"ORDER BY {metric}, {ties}"
        assert (
            f"row_number() OVER ({order}) AS {name}_rank "
            f"FROM eligible{predicate} {order} LIMIT"
        ) in sql
        assert params[f"{name}_rank_1"] == 60
    assert (
        "FROM dense FULL OUTER JOIN lexical ON dense.index_id = lexical.index_id "
        "AND dense.ordinal = lexical.ordinal JOIN eligible ON "
        "eligible.index_id = coalesce(dense.index_id, lexical.index_id) AND "
        "eligible.ordinal = coalesce(dense.ordinal, lexical.ordinal)"
    ) in sql
    contributions = []
    for i, name in enumerate(("dense", "lexical"), 1):
        assert params[f"param_{i}"] == 1.0
        assert params[f"coalesce_{i}"] == 0.0
        contributions.append(
            f"coalesce(%(param_{i})s / CAST((%({name}_rank_1)s + "
            f"{name}.{name}_rank) AS NUMERIC), %(coalesce_{i})s)"
        )
    assert " + ".join(contributions) + " AS fusion_score" in sql
    assert f"ORDER BY fusion_score DESC, {ties} LIMIT" in sql
    limits = re.findall(r"LIMIT %\((\w+)\)s", sql)
    assert [params[k] for k in limits] == [32, 32, options.get("limit", 5)]


def test_mapping_preserves_order_and_provenance(sessions):
    chunk = RetrievedChunk(
        0.2,
        uuid4(),
        "doc",
        7,
        uuid4(),
        "b" * 64,
        "source.pdf",
        uuid4(),
        "c" * 64,
        0,
        2,
        10,
        14,
        "same",
    )
    expected = (
        HybridHit(chunk, 1 / 61 + 1 / 62, 1, 2),
        HybridHit(replace(chunk, ordinal=1, cosine_distance=1.2), 1 / 61, None, 1),
        HybridHit(replace(chunk, ordinal=2, cosine_distance=0.3), 1 / 62, 2, None),
    )
    session = sessions.return_value.__aenter__.return_value
    session.execute.return_value.mappings.return_value = [
        dict(
            **asdict(hit.chunk),
            fusion_score=hit.fusion_score,
            dense_rank=hit.dense_rank,
            lexical_rank=hit.lexical_rank,
        )
        for hit in expected
    ]
    hits = search(sessions, query="x" * 4096)
    assert hits == expected
    with pytest.raises(FrozenInstanceError):
        hits[0].fusion_score = 0


@pytest.mark.parametrize("error", [RuntimeError(), asyncio.CancelledError()])
def test_no_retry_or_fallback(sessions, error):
    session = sessions.return_value.__aenter__.return_value
    session.execute.side_effect = error
    with pytest.raises(type(error)) as caught:
        search(sessions, query="!!!")
    assert caught.value is error
    session.execute.assert_awaited_once()
    sessions.assert_called_once_with()
