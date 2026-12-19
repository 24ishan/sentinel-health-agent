"""Synthetic PDF to published registry index on the isolated PG17 fixture."""

import asyncio
from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pypdf
import pytest
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import test_registry_reservations_postgres as fixture
from app.vector_db.document_preparation import (
    PdfSource,
    PreparationConfig,
    PreparationError,
)
from app.vector_db.registry_contracts import IndexConfiguration
from app.vector_db.registry_ingestion import (
    EmbeddingIdentity,
    IngestionFailure,
    IngestionRequest,
    RegistryIngestion,
    TransientProviderError,
)
from app.vector_db.registry_publication import PublicationStatus, RegistryPublication
from app.vector_db.registry_reservations import RegistryReservations, ReservationStatus
from app.vector_db.registry_staging import RegistryStaging

server = fixture.server
pytestmark = fixture.pytestmark
database = fixture.database
sessions = fixture.sessions
observer = fixture.observer

CONFIG = IndexConfiguration(
    preparation=PreparationConfig(),
    parser_name="pypdf",
    parser_version=pypdf.__version__,
    embedding_provider="synthetic",
    model_name="fake",
    model_sha256="f" * 64,
)


@pytest.fixture
def source(tmp_path):
    def create(label, pages=1, doc=None):
        writer = pypdf.PdfWriter()
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        for number in range(1, pages + 1):
            page = writer.add_blank_page(width=612, height=792)
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
            )
            stream = DecodedStreamObject()
            stream.set_data(
                f"BT /F1 12 Tf 10 700 Td ({label}-{number}) Tj ET".encode("ascii")
            )
            page[NameObject("/Contents")] = stream
        path = tmp_path / uuid4().hex
        writer.write(str(path))
        return IngestionRequest(doc or uuid4(), PdfSource(path, label + ".pdf"), CONFIG)

    return create


class SyntheticProvider:
    identity = EmbeddingIdentity("synthetic", "fake", "f" * 64, 768)

    def __init__(self, observer):
        self.observer = observer
        self.calls = []
        self.failures = set()

    async def embed(self, texts):
        # The observer is the only other client of this test database.
        assert self.observer.execute("""
            SELECT count(*) FROM pg_stat_activity
            WHERE datname=current_database() AND pid<>pg_backend_pid()
              AND xact_start IS NOT NULL
        """).fetchone() == (0,)
        self.calls.append(texts)
        if len(self.calls) in self.failures:
            raise TransientProviderError()
        return [[float(value.split("-")[1])] + [0.0] * 767 for value in texts]


@pytest.fixture
def provider(observer):
    return SyntheticProvider(observer)


@pytest.fixture
def coordinator(sessions, provider):
    _, factory = sessions
    return RegistryIngestion(
        RegistryReservations(factory),
        RegistryStaging(factory),
        RegistryPublication(factory),
        provider,
    )


def pointer(observer, item):
    return observer.execute(
        """
        SELECT active_index_id, publication_generation FROM knowledge_documents WHERE id=%s
    """,
        (item.document_id,),
    ).fetchone()


def state(observer, result):
    return observer.execute(
        """
        SELECT i.status, i.attempts, i.ownership_token IS NULL, i.lease_expires_at IS NULL,
               (SELECT count(*) FROM knowledge_chunks c WHERE c.index_id=i.id)
        FROM knowledge_indexes i WHERE i.id=%s
    """,
        (result.index_id,),
    ).fetchone()


def test_ordered_batches_and_duplicates(
    sessions, observer, source, provider, coordinator
):
    run, _ = sessions
    large = source("large", 65)
    other = source("other")
    missing = replace(
        other,
        document_id=uuid4(),
        source=PdfSource(other.source.path.with_name("absent"), "missing.pdf"),
    )
    first, failed, last = run(coordinator.ingest_batch([large, missing, other]))
    assert [first.status, failed.status, last.status] == [
        PublicationStatus.PUBLISHED,
        PreparationError.READ_FAILED,
        PublicationStatus.PUBLISHED,
    ]
    assert pointer(observer, missing) is None
    assert first.content_sha256 == sha256(large.source.path.read_bytes()).hexdigest()
    assert pointer(observer, large) == (first.index_id, 1)
    assert state(observer, first) == ("READY", 1, True, True, 65)
    assert [len(batch) for batch in provider.calls] == [32, 32, 1, 1]
    assert provider.calls[-1] == ("other-1",)
    assert observer.execute(
        """
        SELECT ordinal, page_number, content, (embedding::real[])[1]
        FROM knowledge_chunks WHERE index_id=%s ORDER BY ordinal
    """,
        (first.index_id,),
    ).fetchall() == [(i - 1, i, f"large-{i}", i) for i in range(1, 66)]
    renamed = replace(large, source=replace(large.source, source_name="new.pdf"))
    assert (
        run(coordinator.ingest_one(renamed)).status == ReservationStatus.ALREADY_ACTIVE
    )
    assert len(provider.calls) == 4
    assert observer.execute(
        "SELECT source_name FROM knowledge_revisions WHERE document_id=%s",
        (large.document_id,),
    ).fetchall() == [("large.pdf",)]


def test_mismatch_and_source_changes_before_reservation(
    sessions, observer, source, provider, coordinator
):
    run, _ = sessions
    item = source("first")
    provider.identity = replace(provider.identity, model_sha256="a" * 64)
    assert run(coordinator.ingest_one(item)).status == IngestionFailure.MODEL_MISMATCH
    provider.identity = SyntheticProvider.identity
    wrong = replace(item, config=replace(CONFIG, parser_version="other"))
    assert run(coordinator.ingest_one(wrong)).status == IngestionFailure.PARSER_MISMATCH
    retry = replace(
        item,
        retry=True,
        expected_content_sha256=sha256(item.source.path.read_bytes()).hexdigest(),
    )
    item.source.path.write_bytes(source("changed").source.path.read_bytes())
    assert run(coordinator.ingest_one(retry)).status == IngestionFailure.SOURCE_CHANGED
    assert pointer(observer, item) is None and not provider.calls


def test_failed_replacement_and_explicit_retry(
    sessions, observer, source, provider, coordinator
):
    run, _ = sessions
    item = source("first")
    first = run(coordinator.ingest_one(item))
    old = "SELECT content,embedding::text FROM knowledge_chunks WHERE index_id=%s"
    before = observer.execute(old, (first.index_id,)).fetchall()
    replacement = source("second", 33, item.document_id)
    provider.failures = {3, 4}
    failed = run(coordinator.ingest_one(replacement))
    assert failed.status == IngestionFailure.PROVIDER_FAILED
    assert state(observer, failed) == ("FAILED", 1, True, True, 32)
    assert pointer(observer, item) == (first.index_id, 1)
    assert provider.calls[2] == provider.calls[3] == ("second-33",)
    assert (
        run(coordinator.ingest_one(replacement)).status
        == ReservationStatus.RETRY_REQUIRED
    )
    assert len(provider.calls) == 4

    retry = replace(
        replacement, retry=True, expected_content_sha256=failed.content_sha256
    )
    original = retry.source.path.read_bytes()
    retry.source.path.write_bytes(item.source.path.read_bytes())
    assert run(coordinator.ingest_one(retry)).status == IngestionFailure.SOURCE_CHANGED
    assert state(observer, failed) == ("FAILED", 1, True, True, 32)
    retry.source.path.write_bytes(original)
    provider.failures = {5}
    published = run(coordinator.ingest_one(retry))
    assert published.status == PublicationStatus.PUBLISHED
    assert published.index_id == failed.index_id
    assert state(observer, published) == ("READY", 2, True, True, 33)
    assert provider.calls[4] == provider.calls[5]
    assert (
        run(coordinator.ingest_one(item)).status == ReservationStatus.COMPLETED_INACTIVE
    )
    assert len(provider.calls) == 7
    assert pointer(observer, item) == (published.index_id, 2)
    assert observer.execute(old, (first.index_id,)).fetchall() == before


def test_cancellation_stops_intake(sessions, observer, source, provider, coordinator):
    run, _ = sessions
    item, other = source("interrupted"), source("later")
    entered = asyncio.Event()

    async def wait(texts):
        entered.set()
        await asyncio.Event().wait()

    provider.embed = wait

    async def interrupt():
        async with asyncio.timeout(5):
            task = asyncio.create_task(coordinator.ingest_batch([item, other]))
            await entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    run(interrupt())
    assert pointer(observer, item) == (None, 0) and pointer(observer, other) is None
    replay = run(coordinator.ingest_one(item))
    assert replay.status == ReservationStatus.IN_PROGRESS
    assert state(observer, replay) == ("STAGING", 1, False, False, 0)


def test_ambiguous_publication_replays_without_embedding(
    sessions, observer, source, provider, coordinator
):
    run, factory = sessions
    item = source("lost")
    uncertain = RegistryIngestion(
        RegistryReservations(factory),
        RegistryStaging(factory),
        RegistryPublication(fixture.ObservedTransactions(factory, lose_ack=True)),
        provider,
    )
    with pytest.raises(ConnectionError):
        run(uncertain.ingest_one(item))
    replay = run(coordinator.ingest_one(item))
    assert replay.status == ReservationStatus.ALREADY_ACTIVE
    assert pointer(observer, item) == (replay.index_id, 1)
    assert state(observer, replay) == ("READY", 1, True, True, 1)
    assert len(provider.calls) == 1
