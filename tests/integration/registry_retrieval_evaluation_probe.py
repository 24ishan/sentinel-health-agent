"""Explicit opt-in only. Requires separate approval for PG17 and the endpoint."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pytest
from ollama import AsyncClient
from sqlalchemy import text

from app.vector_db.registry_hybrid import RegistryHybridRetrieval
from app.vector_db.registry_ingestion import RegistryIngestion
from app.vector_db.registry_publication import PublicationStatus, RegistryPublication
from app.vector_db.registry_reservations import RegistryReservations
from app.vector_db.registry_retrieval import RegistryRetrieval
from app.vector_db.registry_staging import RegistryStaging
from tests import retrieval_evaluation as ev
from tests.retrieval_evaluation_run import RequestGuard, evaluate, opted_in

# Validate before exposing any disposable fixtures to pytest.
if not opted_in(os.environ):
    pytest.skip(
        "Explicit PG17 and retrieval evaluation opt-ins required",
        allow_module_level=True,
    )
if not __debug__ or os.getenv("OLLAMA_API_KEY") or os.getenv("OLLAMA_HOST"):
    raise RuntimeError("Require assertions and unset Ollama credentials and host")
ENDPOINT = os.environ["SENTINEL_PROBE_ENDPOINT"]
GUARD = RequestGuard(ENDPOINT)
# Historical fixtures use sibling imports and the tests/unit PDF writer.
import registry_retrieval_e2e_probe as c2  # noqa: E402

server = c2.server
database = c2.database
sessions = c2.sessions
observer = c2.observer
pytestmark = c2.pytestmark


async def exercise(client, factory, conn, items):
    documents = c2.CapturingProvider(client, ev.EXPECTED)
    async with asyncio.timeout(60):
        await documents.initialize()
    ingestion = RegistryIngestion(
        RegistryReservations(factory),
        RegistryStaging(factory),
        RegistryPublication(factory),
        documents,
        batch_attempts=1,
        document_timeout=60,
    )
    vectors, outcomes = {}, []
    for item in items:
        outcome = await ingestion.ingest_one(item)
        assert outcome.status == PublicationStatus.PUBLISHED
        assert outcome.document_id == item.document_id and outcome.generation == 1
        assert outcome.content_sha256 == item.expected_content_sha256
        vectors[item.document_id] = documents.last
        outcomes.append(outcome)
    citations = c2.verify_publications(conn, items, outcomes, vectors)
    before = c2.snapshot(conn)
    questions = c2.CapturingProvider(client, ev.EXPECTED)
    async with asyncio.timeout(60):
        await questions.initialize()
    try:
        return await evaluate(
            questions,
            RegistryRetrieval(factory),
            RegistryHybridRetrieval(factory),
            lambda hits, vector: c2.check_search(hits, citations, vectors, vector),
        )
    finally:
        assert c2.snapshot(conn) == before


def test_controlled_evaluation(database, sessions, observer):
    run, factory = sessions
    db, version = observer.execute(
        "SELECT current_database(), extversion FROM pg_extension WHERE extname='vector'"
    ).fetchone()
    assert db == database
    print("pgvector", version, "identity", ev.EXPECTED, "config", c2.CONFIG.fingerprint)

    async def probe():
        async with asyncio.timeout(300):
            async with factory() as session:
                actual = await session.scalar(text("SELECT current_database()"))
                assert actual == database
            with TemporaryDirectory() as directory:
                items = c2.prepare_inputs(Path(directory))
                client = AsyncClient(
                    host=ENDPOINT,
                    timeout=httpx.Timeout(60, connect=10, write=10, pool=10),
                    trust_env=False,
                    follow_redirects=False,
                    event_hooks={"request": [GUARD]},
                )
                try:
                    async with client._client:
                        report = await exercise(client, factory, observer, items)
                finally:
                    print("POST attempts", GUARD.posts, "GET attempts", GUARD.reads)
                    assert client._client.is_closed
            assert not Path(directory).exists()
            GUARD.verify_complete()
            print("Client closed, temporary PDFs removed, registry unchanged")
            print(json.dumps(report, sort_keys=True, allow_nan=False))

    run(probe())
