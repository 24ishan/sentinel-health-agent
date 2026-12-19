"""Hybrid reads against the dense suite's isolated, per-case PG17 databases."""

import asyncio
import math
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import UUID

import pytest
from psycopg import sql
from sqlalchemy import text

import test_registry_reservations_postgres as fixture
import test_registry_retrieval_postgres as dense
from app.vector_db.registry_hybrid import HybridHit, RegistryHybridRetrieval
from app.vector_db.registry_publication import RegistryPublication
from app.vector_db.registry_retrieval import RetrievedChunk

pytestmark = dense.pytestmark
server = dense.server
database = dense.database
sessions = dense.sessions
observer = dense.observer
stage = dense.stage
source = dense.source
IDENTITY = dense.IDENTITY
QUERY = dense.QUERY


@pytest.fixture
def publish(sessions, stage):
    run, factory = sessions

    def create(item, vectors=(QUERY,)):
        target = stage(item, vectors)
        run(RegistryPublication(factory).publish(target))
        return target

    return create


@pytest.fixture
def read(sessions):
    run, factory = sessions
    reader = RegistryHybridRetrieval(factory)

    def search(query, vector=QUERY, limit=32):
        return run(reader.search(query, vector, IDENTITY, limit))

    return search


def check(hit, target, ordinal, distance, dr, lr, generation=1, display=None):
    """Expected positions come from the synthetic corpus, never from SQL output."""
    assert type(hit) is HybridHit
    assert type(hit.fusion_score) is float
    assert type(hit.chunk) is RetrievedChunk
    assert type(hit.chunk.cosine_distance) is float
    assert math.isfinite(hit.chunk.cosine_distance)
    assert (hit.dense_rank, hit.lexical_rank) == (dr, lr)
    for rank in (hit.dense_rank, hit.lexical_rank):
        assert rank is None or type(rank) is int
    expected = sum(1 / (60 + rank) for rank in (dr, lr) if rank is not None)
    assert hit.fusion_score == pytest.approx(expected, abs=1e-14)
    chunk = target.prepared.chunks[ordinal]
    assert hit.chunk == RetrievedChunk(
        cosine_distance=pytest.approx(distance, abs=1e-6),
        document_id=target.document_id,
        display_name=display or target.prepared.source_name,
        publication_generation=generation,
        revision_id=target.revision_id,
        content_sha256=target.prepared.content_sha256,
        source_name=target.prepared.source_name,
        index_id=target.lease.index_id,
        config_sha256=target.config.fingerprint,
        ordinal=ordinal,
        page_number=chunk.page_number,
        start_offset=chunk.start,
        end_offset=chunk.end,
        content=chunk.text,
    )


def test_simple_terms_and_overlap(read, publish, source):
    assert read("ECG") == ()
    # Two occurrences outrank one. Dense proximity favors the single occurrence.
    a = publish(source("the ECG rate sample", doc=UUID(int=2)), (dense.ORTHOGONAL,))
    b = publish(source("ECG ECG sample"), (dense.OPPOSITE,))
    c = publish(source("the rate sample", doc=UUID(int=1)))
    cases = [
        ("  ecg! ", [(b, 2, 3, 1), (a, 1, 2, 2), (c, 0, 1, None)]),
        ("ECG, rate", [(a, 1, 2, 1), (c, 0, 1, None), (b, 2, 3, None)]),
        ("the", [(c, 0, 1, 1), (a, 1, 2, 2), (b, 2, 3, None)]),
    ]
    # For ECG, ranks (3,1) narrowly beat (2,2) under reciprocal fusion.
    for query, expected in cases:
        hits = read(query)
        print(query, [(h.dense_rank, h.lexical_rank, h.fusion_score) for h in hits])
        for hit, (target, distance, dr, lr) in zip(hits, expected, strict=True):
            check(hit, target, 0, distance, dr, lr)


def test_disjoint_depth_ties_and_limits(read, publish, source):
    # 32 nearer matches with one term occurrence, 32 farther ones with two.
    # The first in each group is 33rd in the other branch. Identical PDF
    # content across the two near documents must not collapse their chunks.
    item = source("pulse sample", pages=16, doc=UUID(int=1))
    second = publish(replace(item, document_id=UUID(int=2)), (QUERY,) * 16)
    first = publish(item, (QUERY,) * 16)
    far = publish(
        source("pulse pulse sample", pages=32, doc=UUID(int=3)),
        (dense.OPPOSITE,) * 32,
    )
    hits = read("pulse")
    assert len(hits) == 32
    for i in range(16):
        check(hits[2 * i], first, i, 0, i + 1, None)
        check(hits[2 * i + 1], far, i, 2, None, i + 1)
    for limit in (1, 5, 31, 32):
        assert read("pulse", limit=limit) == hits[:limit]
    # Equal lexical weights put the same 32 chunks in both lists.
    for i, hit in zip(range(32), read("sample"), strict=True):
        check(hit, first if i < 16 else second, i % 16, 0, i + 1, i + 1)
    # Without lexical candidates the dense cutoff itself becomes visible.
    for query in ("unmatched", "!!! ..."):
        results = read(query)
        assert len(results) == 32
        for i, hit in enumerate(results):
            check(hit, first if i < 16 else second, i % 16, 0, i + 1, None)


def test_eligibility_before_both_limits(read, publish, source, stage, observer):
    # Each excluded population alone could fill both top-32 lists.
    label = "pulse pulse excluded"
    vectors = (QUERY,) * 32
    old = publish(source(label, pages=32), vectors)
    active = publish(source("pulse current", doc=old.document_id), (dense.OPPOSITE,))
    for field in ("embedding_provider", "model_name", "model_sha256"):
        value = "a" * 64 if field == "model_sha256" else "other"
        config = replace(dense.CONFIG, **{field: value})
        publish(replace(source(label, pages=32), config=config), vectors)
    staged = stage(source(label, pages=32), vectors)
    observer.execute(
        "UPDATE knowledge_documents SET active_index_id=%s, publication_generation=1 "
        "WHERE id=%s",
        (staged.lease.index_id, staged.document_id),
    )
    (hit,) = read("pulse")
    check(hit, active, 0, 2, 1, 1, generation=2, display="pulse pulse excluded.pdf")


@pytest.mark.parametrize("scale", [1e-30, 1e30])
def test_extreme_cosines(read, publish, source, scale):
    vectors = (dense.axis(-1e30), dense.axis(0, scale), dense.axis(1e-30))
    target = publish(source("axes sample", pages=3), vectors)
    hits = read("axes", dense.axis(scale))
    print("scale", scale, [(h.chunk.ordinal, h.chunk.cosine_distance) for h in hits])
    # Swapping (1,3) and (3,1) ties exactly, then ordinal wins.
    for hit, ordinal in zip(hits, (0, 2, 1), strict=True):
        check(hit, target, ordinal, 2 - ordinal, 3 - ordinal, ordinal + 1)


def test_replacement_snapshot(sessions, publish, source, stage):
    run, factory = sessions
    old = publish(source("pulse old", pages=3), (QUERY,) * 3)
    new = stage(source("pulse new", pages=3, doc=old.document_id), (QUERY,) * 3)
    writer = fixture.ObservedTransactions(factory, pause=True)

    @asynccontextmanager
    async def separate_reader():
        async with factory() as session:
            assert await session.scalar(text("SELECT pg_backend_pid()")) != writer.pid
            yield session

    async def verify(reader, target, generation):
        hits = await reader.search("pulse", QUERY, IDENTITY)
        for hit, i in zip(hits, range(3), strict=True):
            check(hit, target, i, 0, i + 1, i + 1, generation, "pulse old.pdf")

    async def exercise():
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            task = group.create_task(RegistryPublication(writer).publish(new))
            await writer.pending.wait()
            await verify(RegistryHybridRetrieval(separate_reader), old, 1)
            assert not task.done()
            writer.release.set()
            await task
            await verify(RegistryHybridRetrieval(factory), new, 2)

    run(exercise())


def test_read_only(read, publish, observer, source):
    target = publish(source("pulse registry"), (dense.OPPOSITE,))
    observer.execute(
        "CREATE TABLE synthetic_legacy AS SELECT 1 AS id, 'pulse pulse' AS content, "
        "%s::vector(768) AS embedding",
        (QUERY,),
    )

    def snapshot():
        return [
            observer.execute(
                sql.SQL(
                    "SELECT xmin::text, to_jsonb(t)::text FROM {} t ORDER BY 2"
                ).format(sql.Identifier(table))
            ).fetchall()
            for table in (
                "synthetic_legacy",
                "knowledge_documents",
                "knowledge_revisions",
                "knowledge_indexes",
                "knowledge_chunks",
            )
        ]

    before = snapshot()
    (hit,) = read("pulse")
    check(hit, target, 0, 2, 1, 1)
    assert snapshot() == before
