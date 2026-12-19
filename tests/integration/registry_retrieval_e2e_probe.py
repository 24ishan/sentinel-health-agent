"""Explicit C2 probe only. Requires disposable PG17 and synthetic Ollama approval."""

import asyncio
import json
import math
import os
from dataclasses import replace
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import UUID

import httpx
import pypdf
from ollama import AsyncClient
from psycopg import sql
from sqlalchemy import text

import test_registry_reservations_postgres as fixture
from registry_retrieval_probe import DOCUMENTS, EXPECTED, QUESTIONS, cosine_distance
from test_document_preparation import pdf_bytes
from app.vector_db.document_preparation import (
    PdfSource,
    PreparationConfig,
    PreparedChunk,
    prepare_pdf,
)
from app.vector_db.ollama_embedding_provider import OllamaEmbeddingProvider
from app.vector_db.registry_contracts import IndexConfiguration
from app.vector_db.registry_ingestion import IngestionRequest, RegistryIngestion
from app.vector_db.registry_publication import PublicationStatus, RegistryPublication
from app.vector_db.registry_query import RegistryQuery
from app.vector_db.registry_reservations import RegistryReservations
from app.vector_db.registry_retrieval import RegistryRetrieval, RetrievedChunk
from app.vector_db.registry_staging import RegistryStaging, _float32

server = fixture.server
database = fixture.database
sessions = fixture.sessions
observer = fixture.observer
pytestmark = fixture.pytestmark

TOLERANCE = 1e-5
CONFIG = IndexConfiguration(
    preparation=PreparationConfig(),
    parser_name="pypdf",
    parser_version=pypdf.__version__,
    embedding_provider=EXPECTED.provider,
    model_name=EXPECTED.model_name,
    model_sha256=EXPECTED.model_sha256,
    dimension=EXPECTED.dimension,
)
INPUTS = tuple(t for _, t in DOCUMENTS) + tuple(t for _, t, _ in QUESTIONS)


def prepare_inputs(directory):
    items = []
    for n, (label, content) in enumerate(DOCUMENTS, 1):
        path = directory / f"{label}.pdf"
        data = pdf_bytes(content)
        path.write_bytes(data)
        source = PdfSource(path, path.name)
        prepared = prepare_pdf(source, CONFIG.preparation)
        digest = sha256(data).hexdigest()
        assert prepared.content_sha256 == digest and prepared.page_count == 1
        assert prepared.chunks == (PreparedChunk(0, 1, 0, len(content), content),)
        items.append(
            IngestionRequest(
                UUID(int=n), source, CONFIG, expected_content_sha256=digest
            )
        )
    assert len(items) == len(QUESTIONS) == 6
    print("Verified six exact single-page, single-chunk PDF extractions")
    return items


class RequestGuard:
    def __init__(self, endpoint):
        url = httpx.URL(endpoint)
        if (
            url.scheme != "http"
            or not url.host
            or url.port != 11434
            or url.userinfo
            or url.raw_path != b"/"
            or url.fragment
        ):
            raise ValueError("Explicit authorized HTTP base URL required")
        self.catalog = url.copy_with(path="/api/tags")
        self.embedding = url.copy_with(path="/api/embed")
        self.attempts = 0
        self.reads = 0

    async def __call__(self, request):
        if (
            "authorization" in request.headers
            or "proxy-authorization" in request.headers
        ):
            raise RuntimeError("Credentials prohibited")
        if request.method == "GET" and request.url == self.catalog:
            self.reads += 1
            return
        if request.method != "POST" or request.url != self.embedding:
            raise RuntimeError("Unexpected destination or operation")
        if self.attempts >= 12:
            raise RuntimeError("Embedding request budget exhausted")
        if json.loads(request.content) != {
            "model": EXPECTED.model_name,
            "input": [INPUTS[self.attempts]],
            "truncate": False,
        }:
            raise RuntimeError("Expected next frozen raw input without truncation")
        # Charge the attempt before HTTPX sends it, even if no response arrives.
        self.attempts += 1


class CapturingProvider(OllamaEmbeddingProvider):
    """Observe the adapter's result without changing what the caller receives."""

    async def embed(self, texts):
        response = await super().embed(texts)
        (vector,) = response
        self.last = _float32(vector)
        return response


def snapshot(conn):
    result = {}
    for table in (
        "knowledge_documents",
        "knowledge_revisions",
        "knowledge_indexes",
        "knowledge_chunks",
    ):
        rows = conn.execute(
            sql.SQL("SELECT xmin::text, t::text FROM {} t ORDER BY 2").format(
                sql.Identifier(table)
            )
        ).fetchall()
        assert len(rows) == 6
        result[table] = sha256(json.dumps(rows).encode()).digest()
    return result


def verify_publications(conn, items, outcomes, vectors):
    rows = conn.execute("""
        SELECT d.id, d.display_name, d.publication_generation, r.id,
               r.content_sha256, r.source_name, i.id, i.config_sha256,
               c.ordinal, c.page_number, c.start_offset, c.end_offset, c.content,
               i.configuration, c.embedding::real[]
        FROM knowledge_documents d
        JOIN knowledge_indexes i ON i.id=d.active_index_id AND i.document_id=d.id
        JOIN knowledge_revisions r ON r.id=i.revision_id AND r.document_id=d.id
        JOIN knowledge_chunks c ON c.index_id=i.id
        WHERE i.status='READY' AND i.expected_pages=1 AND i.expected_chunks=1
        ORDER BY d.id
    """).fetchall()
    citations = {}
    for row, item, outcome, (_, content) in zip(
        rows, items, outcomes, DOCUMENTS, strict=True
    ):
        revision = row[3]
        assert isinstance(revision, UUID)
        assert row[:13] == (
            item.document_id,
            item.source.source_name,
            1,
            revision,
            item.expected_content_sha256,
            item.source.source_name,
            outcome.index_id,
            CONFIG.fingerprint,
            0,
            1,
            0,
            len(content),
            content,
        )
        assert row[13] == CONFIG.canonical_json()
        assert _float32(row[14]) == vectors[item.document_id]
        citations[item.document_id] = RetrievedChunk(0.0, *row[:13])
    assert len(citations) == 6
    print("Verified six active READY indexes, model identity, vectors and provenance")
    return citations


def check_search(hits, citations, vectors, query):
    ids = [hit.document_id for hit in hits]
    assert len(ids) == 6 and set(ids) == set(citations)
    assert hits == tuple(sorted(hits, key=lambda h: (h.cosine_distance, h.document_id)))
    reference = {key: cosine_distance(query, v) for key, v in vectors.items()}
    errors = []
    for hit in hits:
        assert replace(hit, cosine_distance=0.0) == citations[hit.document_id]
        error = abs(hit.cosine_distance - reference[hit.document_id])
        assert error <= TOLERANCE, (hit.document_id, hit.cosine_distance, reference)
        errors.append(error)

    # Two independently rounded distances can reverse within twice the tolerance.
    near = 0
    for left, right in combinations(ids, 2):
        gap = reference[right] - reference[left]
        if abs(gap) <= 2 * TOLERANCE:
            near += 1
            print("Near-tie in SQL order", left, right, "reference gap", gap)
        else:
            assert gap > 0, (left, right, gap)
    return max(errors), near


async def exercise(client, factory, conn, items):
    start = perf_counter()
    documents = CapturingProvider(client, EXPECTED)
    async with asyncio.timeout(60):
        await documents.initialize()
    print("Initialized", documents.identity)
    ingestion = RegistryIngestion(
        RegistryReservations(factory),
        RegistryStaging(factory),
        RegistryPublication(factory),
        documents,
        batch_attempts=1,
    )
    vectors, outcomes = {}, []
    labels = {}
    for item, (label, _) in zip(items, DOCUMENTS, strict=True):
        outcome = await ingestion.ingest_one(item)
        assert outcome.status == PublicationStatus.PUBLISHED, (label, outcome.status)
        assert outcome.document_id == item.document_id and outcome.generation == 1
        assert outcome.content_sha256 == item.expected_content_sha256
        outcomes.append(outcome)
        vectors[item.document_id] = documents.last
        labels[item.document_id] = label
    print(f"Ingestion including initialization {perf_counter() - start:.3f}s")
    citations = verify_publications(conn, items, outcomes, vectors)
    before = snapshot(conn)

    start = perf_counter()
    questions = CapturingProvider(client, EXPECTED)
    async with asyncio.timeout(60):
        await questions.initialize()
    service = RegistryQuery(questions, RegistryRetrieval(factory), EXPECTED)
    ranks, errors = [], []
    near_ties = 0
    for qid, question, expected in QUESTIONS:
        tick = perf_counter()
        hits = await service.search_text(question, limit=6)
        elapsed = perf_counter() - tick
        ranked = [labels[hit.document_id] for hit in hits]
        rank = ranked.index(expected)
        print(qid, expected, "rank", rank + 1, "SQL order", *ranked, f"{elapsed:.3f}s")
        error, near = check_search(hits, citations, vectors, questions.last)
        ranks.append(rank + 1)
        errors.append(error)
        near_ties += near
    print(f"Queries including initialization and checks {perf_counter() - start:.3f}s")
    assert snapshot(conn) == before
    mrr = math.fsum(1 / rank for rank in ranks) / len(ranks)
    print(f"Registry unchanged, top-1={ranks.count(1)}/6 MRR={mrr:.6f}")
    print(f"36 distances, max error={max(errors):.12g}, near-ties={near_ties}")


def test_controlled_retrieval(database, sessions, observer):
    start = perf_counter()
    endpoint = os.environ["SENTINEL_PROBE_ENDPOINT"]
    guard = RequestGuard(endpoint)
    run, factory = sessions
    db, version = observer.execute(
        "SELECT current_database(), extversion FROM pg_extension WHERE extname='vector'"
    ).fetchone()
    assert db == database
    print(f"Verified {db}, pgvector {version}")

    async def probe():
        async with factory() as session:
            assert await session.scalar(text("SELECT current_database()")) == database
        with TemporaryDirectory() as directory:
            items = prepare_inputs(Path(directory))
            client = AsyncClient(
                host=endpoint,
                timeout=httpx.Timeout(60, connect=10, write=10, pool=10),
                trust_env=False,
                follow_redirects=False,
                event_hooks={"request": [guard]},
            )
            try:
                async with client._client:
                    await exercise(client, factory, observer, items)
            finally:
                print(
                    f"Embedding attempts={guard.attempts}, catalog reads={guard.reads}, "
                    f"client closed={client._client.is_closed}"
                )
            assert client._client.is_closed and guard.attempts == 12

    async def bounded():
        async with asyncio.timeout(300):
            await probe()

    run(bounded())
    print(f"Probe elapsed {perf_counter() - start:.3f}s, temporary PDFs removed")
