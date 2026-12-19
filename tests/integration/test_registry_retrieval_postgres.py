"""Registry-only reads in fresh case databases on one disposable PG17 server."""

import asyncio
import json
import math
from contextlib import asynccontextmanager
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pytest
from psycopg import sql
from sqlalchemy import text

import test_knowledge_registry_postgres as schema
import test_registry_ingestion_postgres as ingestion
import test_registry_reservations_postgres as fixture
from app.vector_db.document_preparation import prepare_pdf
from app.vector_db.registry_ingestion import EmbeddingIdentity
from app.vector_db.registry_models import RegistryBase
from app.vector_db.registry_publication import RegistryPublication
from app.vector_db.registry_reservations import RegistryReservations
from app.vector_db.registry_retrieval import RegistryRetrieval, RetrievedChunk
from app.vector_db.registry_staging import RegistryStaging, StagingTarget

server = fixture.server
pytestmark = fixture.pytestmark
sessions = fixture.sessions
observer = fixture.observer
source = ingestion.source
CONFIG = ingestion.CONFIG
IDENTITY = EmbeddingIdentity(
    CONFIG.embedding_provider, CONFIG.model_name, CONFIG.model_sha256, 768
)


def axis(x, y=0.0):
    return [x, y] + [0.0] * 766


QUERY = axis(1.0)
ORTHOGONAL = axis(0.0, 1.0)
OPPOSITE = axis(-1.0)


@pytest.fixture
def database(server):
    # Search spans all documents, so the module-scoped reservation DB cannot be shared.
    db = server.new_database()
    with server.connect(db) as conn:
        conn.execute("CREATE EXTENSION vector")
        version = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname='vector'"
        ).fetchone()[0]
        print(f"Fresh retrieval case {db}, pgvector {version}")

    async def create():
        engine = server.engine(db)
        try:
            async with engine.begin() as connection:
                assert await connection.scalar(text("SELECT current_database()")) == db
                await connection.run_sync(RegistryBase.metadata.create_all)
        finally:
            await engine.dispose()

    asyncio.run(create())
    return db


@pytest.fixture
def stage(sessions):
    run, factory = sessions
    reservations = RegistryReservations(factory)
    staging = RegistryStaging(factory)

    def prepare(item, vectors=(QUERY,)):
        doc, config = item.document_id, item.config
        pdf = prepare_pdf(item.source, config.preparation)
        grant = run(reservations.reserve(doc, pdf, config))
        target = StagingTarget(doc, grant.revision_id, grant.lease, pdf, config)
        run(staging.begin(target))
        pairs = zip(pdf.chunks, vectors, strict=True)
        assert run(staging.store_batch(target, pairs)) == len(vectors)
        return target

    return prepare


def test_active_pointer_alone_is_insufficient(sessions, stage, source, observer):
    run, factory = sessions
    reader = RegistryRetrieval(factory)
    assert run(reader.search(QUERY, IDENTITY)) == ()
    target = stage(source("pointer"))
    assert run(reader.search(QUERY, IDENTITY)) == ()

    # The schema permits a same-document pointer independently of lifecycle status.
    key = target.lease.index_id
    observer.execute(
        "UPDATE knowledge_documents SET active_index_id=%s, publication_generation=1 "
        "WHERE id=%s",
        (key, target.document_id),
    )
    for status in ("STAGING", "RESERVED", "FAILED", "READY"):
        leased = status in ("STAGING", "RESERVED")
        observer.execute(
            "UPDATE knowledge_indexes SET status=%s, "
            "ownership_token=CASE WHEN %s THEN ownership_token END, "
            "lease_expires_at=CASE WHEN %s THEN lease_expires_at END WHERE id=%s",
            (status, leased, leased, key),
        )
        hits = run(reader.search(QUERY, IDENTITY))
        assert [h.index_id for h in hits] == ([key] if status == "READY" else [])


def test_identity_before_limit_and_provenance(sessions, stage, source):
    run, factory = sessions
    publisher = RegistryPublication(factory)
    reader = RegistryRetrieval(factory)
    for config in (
        replace(CONFIG, embedding_provider="other"),
        replace(CONFIG, model_name="other"),
        replace(CONFIG, model_sha256="e" * 64),
    ):
        # Each incompatible candidate would win at distance zero.
        run(publisher.publish(stage(replace(source("near"), config=config))))

    item = source("duplicate", pages=3, doc=UUID(int=1))
    different = replace(CONFIG, preparation=replace(CONFIG.preparation, chunk_size=500))
    other = replace(item, document_id=UUID(int=2), config=different)
    vectors = (ORTHOGONAL, OPPOSITE, ORTHOGONAL)
    second = stage(other, vectors)
    first = stage(item, vectors)
    for target in (second, first):
        run(publisher.publish(target))
    assert first.prepared.content_sha256 == second.prepared.content_sha256
    assert first.revision_id != second.revision_id
    assert first.config.fingerprint != second.config.fingerprint

    expected = [
        (first, 0),
        (first, 2),
        (second, 0),
        (second, 2),
        (first, 1),
        (second, 1),
    ]
    hits = run(reader.search(QUERY, IDENTITY, limit=32))
    assert run(reader.search(QUERY, IDENTITY, limit=3)) == hits[:3]
    for hit, (target, ordinal) in zip(hits, expected, strict=True):
        chunk = target.prepared.chunks[ordinal]
        assert hit == RetrievedChunk(
            cosine_distance=pytest.approx(2.0 if ordinal == 1 else 1.0, abs=1e-6),
            document_id=target.document_id,
            display_name="duplicate.pdf",
            publication_generation=1,
            revision_id=target.revision_id,
            content_sha256=target.prepared.content_sha256,
            source_name="duplicate.pdf",
            index_id=target.lease.index_id,
            config_sha256=target.config.fingerprint,
            ordinal=ordinal,
            page_number=chunk.page_number,
            start_offset=chunk.start,
            end_offset=chunk.end,
            content=chunk.text,
        )


def test_json_scalar_types_are_significant(sessions, observer):
    run, factory = sessions
    identity = EmbeddingIdentity("true", "42", "1" * 64, 768)
    fields = dict(
        json.loads(CONFIG.canonical_json()),
        embedding_provider=identity.provider,
        model_name=identity.model_name,
        model_sha256=identity.model_sha256,
    )
    # Each scalar's text representation matches, but only the control is all strings.
    for change in (
        {"embedding_provider": True},
        {"model_name": 42},
        {"model_sha256": int(identity.model_sha256)},
        {},
    ):
        doc, revision = schema.document(observer)
        raw = json.dumps(fields | change, sort_keys=True, separators=(",", ":"))
        config = SimpleNamespace(
            canonical_json=lambda: raw, fingerprint=sha256(raw.encode()).hexdigest()
        )
        key = schema.index_row(observer, doc, revision, config=config)
        observer.execute(
            "INSERT INTO knowledge_chunks "
            "(index_id, ordinal, page_number, start_offset, end_offset, content, embedding) "
            "VALUES (%s, 0, 1, 0, 4, 'type', %s::vector)",
            (key, QUERY),
        )
        observer.execute(
            "UPDATE knowledge_documents SET active_index_id=%s, publication_generation=1 "
            "WHERE id=%s",
            (key, doc),
        )
    hits = run(RegistryRetrieval(factory).search(QUERY, identity))
    assert [hit.index_id for hit in hits] == [key]


def assert_version(hits, target, generation):
    assert [
        (h.content, h.ordinal, h.index_id, h.revision_id, h.publication_generation)
        for h in hits
    ] == [
        (c.text, c.ordinal, target.lease.index_id, target.revision_id, generation)
        for c in target.prepared.chunks
    ]


def test_publication_lifecycle(sessions, source, stage):
    run, factory = sessions
    publisher = RegistryPublication(factory)
    reader = RegistryRetrieval(factory)

    def read():
        return run(reader.search(QUERY, IDENTITY))

    first = stage(source("first"))
    doc = first.document_id
    assert read() == ()
    run(publisher.publish(first))
    assert_version(read(), first, 1)

    failed = stage(source("failed", doc=doc))
    assert run(RegistryReservations(factory).mark_failed(failed.lease))
    assert_version(read(), first, 1)

    second = stage(source("second", doc=doc))
    assert_version(read(), first, 1)
    run(publisher.publish(second))
    assert_version(read(), second, 2)
    run(publisher.activate(doc, first.lease.index_id, 2))
    assert_version(read(), first, 3)


def test_read_while_replacement_awaits_commit(sessions, source, stage):
    run, factory = sessions
    vectors = (QUERY,) * 3
    old = stage(source("old", pages=3), vectors)
    run(RegistryPublication(factory).publish(old))
    new = stage(source("new", pages=3, doc=old.document_id), vectors)
    writer = fixture.ObservedTransactions(factory, pause=True)

    @asynccontextmanager
    async def separate_reader():
        async with factory() as session:
            pid = await session.scalar(text("SELECT pg_backend_pid()"))
            assert pid != writer.pid
            yield session

    async def exercise():
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            task = group.create_task(RegistryPublication(writer).publish(new))
            await writer.pending.wait()
            pending = await RegistryRetrieval(separate_reader).search(QUERY, IDENTITY)
            assert_version(pending, old, 1)
            assert not task.done()
            writer.release.set()
            await task
            committed = await RegistryRetrieval(factory).search(QUERY, IDENTITY)
            assert_version(committed, new, 2)

    run(exercise())


def test_read_only_and_legacy_exclusion(sessions, observer, source, stage):
    run, factory = sessions
    target = stage(source("registry"), (OPPOSITE,))
    run(RegistryPublication(factory).publish(target))
    observer.execute(
        "CREATE TABLE synthetic_legacy AS SELECT 1 AS id, 'legacy' AS content, "
        "%s::vector(768) AS embedding",
        (QUERY,),
    )

    def snapshot():
        # Include xmin to detect even a same-value update.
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
    hits = run(RegistryRetrieval(factory).search(QUERY, IDENTITY, limit=32))
    assert_version(hits, target, 1)
    assert snapshot() == before


@pytest.mark.parametrize(
    "query_scale,stored_scale",
    [(1.0, 1.0), (1e-30, 1.0), (1e30, 1.0), (1.0, 1e-30), (1.0, 1e30)],
)
def test_cosine_magnitudes(sessions, source, stage, query_scale, stored_scale):
    run, factory = sessions
    # Reverse the expected proximity order so a collapsed score cannot pass on ties.
    vectors = (axis(-stored_scale), axis(0.0, stored_scale), axis(stored_scale))
    target = stage(source("axes", pages=3), vectors)
    run(RegistryPublication(factory).publish(target))
    hits = run(RegistryRetrieval(factory).search(axis(query_scale), IDENTITY))
    observed = [(hit.ordinal, hit.cosine_distance) for hit in hits]
    print(f"query={query_scale:g} stored={stored_scale:g} ranked={observed}")
    assert len(hits) == 3
    assert all(math.isfinite(h.cosine_distance) for h in hits), observed
    assert [h.cosine_distance for h in hits] == pytest.approx([0, 1, 2], abs=1e-6)
    assert [h.ordinal for h in hits] == [2, 1, 0]


@pytest.mark.parametrize("mixed", [False, True], ids=["ordinary", "mixed-extremes"])
def test_dense_cosine_and_limit(sessions, source, stage, mixed):
    run, factory = sessions
    reader = RegistryRetrieval(factory)
    publisher = RegistryPublication(factory)
    small, large = (1e-30, 1e30) if mixed else (1.0, 1.0)
    x = [(i % 17 - 8.5) / 9 for i in range(768)]
    y = [(i % 13 - 6.5) / 7 for i in range(768)]
    query = [v * (large if i % 2 else small) for i, v in enumerate(x)]
    vectors = (
        [large * (b - a) for a, b in zip(x, y, strict=True)],
        y,
        [small * (a + 0.5 * b) for a, b in zip(x, y, strict=True)],
    )
    target = stage(source("dense", pages=3), vectors)
    run(publisher.publish(target))
    wrong = replace(source("closer"), config=replace(CONFIG, model_name="other"))
    run(publisher.publish(stage(wrong, (query,))))

    # Independent double-precision reference on the original synthetic coordinates.
    def distance(vector):
        dot = math.fsum(a * b for a, b in zip(query, vector, strict=True))
        return 1.0 - dot / (math.hypot(*query) * math.hypot(*vector))

    expected = [distance(v) for v in vectors]
    hits = run(reader.search(query, IDENTITY))
    actual = [h.cosine_distance for h in hits]
    order = sorted(range(len(vectors)), key=expected.__getitem__)
    reference = [expected[i] for i in order]
    print(f"dense mixed={mixed} order={order} reference={reference} actual={actual}")
    assert [h.ordinal for h in hits] == order
    assert all(h.index_id == target.lease.index_id for h in hits)
    assert all(math.isfinite(d) for d in actual)
    # Allow float32 conversion, normalization and 768-term accumulation error.
    # This absolute tolerance is far below the gaps between these candidates.
    assert actual == pytest.approx(reference, abs=1e-5)
    assert run(reader.search(query, IDENTITY, limit=1)) == hits[:1]
