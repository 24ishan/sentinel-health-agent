"""Compile PostgreSQL dialect SQL and exercise session doubles. Never create an engine."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateIndex, CreateTable

from app.backend.public_cache.catalog import LIMIT, Article, CacheError, Question
from app.backend.public_cache.postgres import PostgresCache, entries, metadata
from tests.unit.test_public_cache import NOW, PROFILE, VECTOR, entry


def sql(statement):
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


@pytest.fixture
def db():
    sessions = MagicMock()
    session = sessions.begin.return_value.__aenter__.return_value
    session.execute = AsyncMock(return_value=MagicMock())
    return PostgresCache(sessions, utc=lambda: NOW), session.execute


def row():
    return dict(
        namespace=PROFILE.namespace,
        revision=PROFILE.revision,
        compatibility=PROFILE.fingerprint,
        variant="SHOW",
        artifact="OPEN",
        created=entry().created,
        expires=entry().expires,
    )


def test_separate_metadata_and_bounded_schema():
    assert list(metadata.tables) == ["sentinel_public_cache.faq"]
    ddl = sql(CreateTable(entries))
    assert "CREATE TABLE sentinel_public_cache.faq" in ddl
    assert "embedding VECTOR(768) NOT NULL" in ddl
    assert "PRIMARY KEY (namespace, revision, compatibility, variant)" in ddl
    assert "expires > created" in ddl and "interval '1 hour'" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "FOREIGN KEY" not in ddl
    (index,) = entries.indexes
    assert "sentinel_public_cache.faq (namespace, expires)" in sql(CreateIndex(index))


def test_exact_and_cosine_statements(db):
    cache, execute = db
    result = execute.return_value.mappings.return_value
    result.one_or_none.return_value = row()
    assert asyncio.run(cache.exact(PROFILE, Question.SHOW)) == entry()
    exact = execute.await_args.args[0]
    assert "variant =" in sql(exact)
    assert "embedding" not in sql(exact)
    result.__iter__.return_value = [dict(row(), distance=0.05)]
    (candidate,) = asyncio.run(cache.nearest(PROFILE, VECTOR))
    assert candidate.distance == 0.05 and candidate.entry == entry()
    nearest = execute.await_args.args[0]
    assert "embedding <=>" in sql(nearest)
    assert "ORDER BY distance, sentinel_public_cache.faq.variant" in sql(nearest)
    assert "LIMIT" in sql(nearest)
    assert LIMIT in nearest.compile().params.values()
    for statement in (exact, nearest):
        compiled = sql(statement)
        for key in ("namespace", "revision", "compatibility"):
            assert f"faq.{key} =" in compiled
        assert "created <= statement_timestamp()" in compiled
        assert "expires > statement_timestamp()" in compiled
        assert PROFILE.fingerprint in statement.compile().params.values()
        assert PROFILE.namespace in statement.compile().params.values()


def test_insert_immutable_keys_and_conflict_guard(db):
    cache, execute = db
    now = NOW
    item = entry(created=now, expires=now + timedelta(minutes=10))
    asyncio.run(cache.put(PROFILE, item, VECTOR))
    first = execute.await_args.args[0]
    asyncio.run(cache.put(PROFILE, item, VECTOR))
    second = execute.await_args.args[0]
    assert sql(first) == sql(second)
    assert first.compile().params == second.compile().params
    compiled = sql(first)
    assert "INSERT INTO sentinel_public_cache.faq" in compiled
    assert (
        "ON CONFLICT (namespace, revision, compatibility, variant) DO UPDATE"
        in compiled
    )
    assert "expires <= statement_timestamp()" in compiled
    assert "created < excluded.created" in compiled
    assert (
        "statement_timestamp() >=" in compiled and "statement_timestamp() <" in compiled
    )
    updates = compiled.split("DO UPDATE SET ")[1].split(" WHERE")[0]
    for key in ("revision", "namespace", "variant", "compatibility"):
        assert key not in updates
    assert PROFILE.fingerprint in first.compile().params.values()
    assert item.article.value not in first.compile().params.values()
    assert item.question.value not in first.compile().params.values()
    with pytest.raises(ValueError):
        asyncio.run(cache.put(replace(PROFILE, revision=2), item, VECTOR))
    with pytest.raises(ValueError):
        asyncio.run(cache.put(PROFILE, replace(item, article=Article.CLOSE), VECTOR))
    with pytest.raises(ValueError):
        asyncio.run(cache.put(PROFILE, entry(expires=entry().created), VECTOR))
    with pytest.raises(ValueError):
        asyncio.run(cache.put(PROFILE, item, (0.0,) * 768))
    assert execute.await_count == 2


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "postcards-preview"},
        {"revision": 2},
        {"compatibility": "f" * 64},
        {"artifact": "untrusted"},
        {"variant": "unknown"},
    ],
)
def test_storage_rejects_unrelated_row(db, change):
    cache, execute = db
    execute.return_value.mappings.return_value.one_or_none.return_value = {
        **row(),
        **change,
    }
    with pytest.raises(CacheError):
        asyncio.run(cache.exact(PROFILE, Question.SHOW))


def test_expired_only_cleanup_is_bounded(db):
    cache, execute = db
    asyncio.run(cache.purge_expired(PROFILE))
    statement = execute.await_args.args[0]
    compiled = sql(statement)
    assert "DELETE FROM sentinel_public_cache.faq" in compiled
    assert compiled.count("expires <= statement_timestamp()") == 2
    assert "namespace =" in compiled and "LIMIT" in compiled
    assert 64 in statement.compile().params.values()


def test_sanitized_db_failure_and_cancellation(db):
    cache, execute = db
    execute.side_effect = SQLAlchemyError("synthetic-private-marker")
    with pytest.raises(CacheError) as failure:
        asyncio.run(cache.exact(PROFILE, Question.SHOW))
    assert "synthetic-private-marker" not in str(failure.value)
    execute.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cache.nearest(PROFILE, VECTOR))


def test_gateway_to_sql_session_double_round_trip(db):
    from app.backend.model_gateway.execution import Route
    from app.backend.public_cache.workflow import Decision, PublicFAQ

    cache, execute = db
    saved = {}
    dispatched = []

    async def execute_statement(statement):
        compiled = sql(statement)
        result = MagicMock()
        if compiled.startswith("INSERT"):
            params = statement.compile().params
            assert PROFILE.fingerprint in params.values()
            assert "SHOW" in params.values() and "OPEN" in params.values()
            saved.update(row())
        elif "embedding <=>" in compiled:
            result.mappings.return_value.__iter__.return_value = (
                [dict(saved, distance=0.01)] if saved else []
            )
        else:
            name = statement.compile().params["variant_1"]
            result.mappings.return_value.one_or_none.return_value = (
                saved if saved.get("variant") == name else None
            )
        return result

    async def encode(payload, obs):
        dispatched.append("embed")
        obs.effective = PROFILE.embedding
        obs.dispatched = True
        return [VECTOR]

    async def generate(payload, obs):
        dispatched.append("generate")
        obs.effective = PROFILE.generation
        obs.dispatched = True
        return Article.OPEN.value

    async def run():
        execute.side_effect = execute_statement
        faq = PublicFAQ(
            cache,
            PROFILE,
            Route(PROFILE.embedding, encode, PROFILE.embedding_digest, 768),
            Route(PROFILE.generation, generate, PROFILE.generation_digest),
            min_similarity=0.95,
            allow_generation=True,
            utc=lambda: NOW,
        )
        for variant, expected in (
            (Question.SHOW, Decision.MISS),
            (Question.SHOW, Decision.EXACT),
            (Question.OPEN, Decision.SEMANTIC),
        ):
            answer = await faq.answer(
                variant, deadline=asyncio.get_running_loop().time() + 3
            )
            assert answer.report.decision is expected
            assert answer.text == Article.OPEN.value
        await faq.aclose()

    asyncio.run(run())
    assert dispatched == ["embed", "generate", "embed"]
    assert execute.await_count == 6
