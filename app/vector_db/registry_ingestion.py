"""Sequential, caller-driven PDF ingestion. No model client or runtime settings."""

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import islice
from math import isfinite
from typing import Protocol
from uuid import UUID

import pypdf

from app.vector_db.document_preparation import (
    MAX_BATCH_FILES,
    PdfSource,
    PreparationError,
    PreparationFailure,
    PreparedChunk,
    prepare_pdf,
)
from app.vector_db.registry_contracts import IndexConfiguration, RevisionIdentity
from app.vector_db.registry_publication import (
    PublicationRejected,
    PublicationStatus,
    RegistryPublication,
)
from app.vector_db.registry_reservations import RegistryReservations, ReservationStatus
from app.vector_db.registry_staging import (
    MAX_BATCH,
    ChunkConflict,
    RegistryStaging,
    StagingRejected,
    StagingTarget,
    _float32,
)


@dataclass(frozen=True, slots=True)
class IngestionRequest:
    document_id: UUID
    source: PdfSource
    config: IndexConfiguration
    retry: bool = False
    expected_content_sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.document_id, UUID) or type(self.retry) is not bool:
            raise TypeError("Explicit document UUID and boolean retry required")
        if not isinstance(self.source, PdfSource) or not isinstance(
            self.config, IndexConfiguration
        ):
            raise TypeError("Expected a PDF source and indexing configuration")
        if self.retry and self.expected_content_sha256 is None:
            raise ValueError("Retries require the original content SHA-256")
        if self.expected_content_sha256 is not None:
            RevisionIdentity(self.document_id, self.expected_content_sha256)


@dataclass(frozen=True, slots=True)
class EmbeddingIdentity:
    provider: str
    model_name: str
    model_sha256: str
    dimension: int


class ProviderError(Exception):
    """Expected provider failure. No automatic retry by default."""


class TransientProviderError(ProviderError):
    """The same ordered provider request may be attempted again."""


class OrderedEmbeddingProvider(Protocol):
    @property
    def identity(self) -> EmbeddingIdentity:
        """Current resolved identity, available without I/O."""
        ...

    async def embed(self, texts: tuple[str, ...]) -> Sequence[Sequence[float]]:
        """Return one vector per input in exactly the supplied order."""
        ...


class IngestionFailure(StrEnum):
    PARSER_MISMATCH = "PARSER_MISMATCH"
    SOURCE_CHANGED = "SOURCE_CHANGED"
    MODEL_MISMATCH = "MODEL_MISMATCH"
    PROVIDER_FAILED = "PROVIDER_FAILED"
    PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    STAGING_REJECTED = "STAGING_REJECTED"
    PUBLICATION_REJECTED = "PUBLICATION_REJECTED"


@dataclass(frozen=True, slots=True)
class IngestionOutcome:
    document_id: UUID
    status: PreparationError | ReservationStatus | PublicationStatus | IngestionFailure
    content_sha256: str | None = None
    index_id: UUID | None = None
    generation: int | None = None


class _ProviderFailure(Exception):
    def __init__(self, reason: IngestionFailure):
        self.reason = reason


class RegistryIngestion:
    def __init__(
        self,
        reservations: RegistryReservations,
        staging: RegistryStaging,
        publication: RegistryPublication,
        provider: OrderedEmbeddingProvider,
        *,
        call_timeout: float = 60,
        batch_attempts: int = 2,
        document_timeout: float = 900,
    ) -> None:
        for seconds in (call_timeout, document_timeout):
            if (
                type(seconds) not in (int, float)
                or not isfinite(seconds)
                or seconds <= 0
            ):
                raise ValueError("Timeouts must be finite positive seconds")
        if type(batch_attempts) is not int or batch_attempts not in (1, 2):
            raise ValueError("Allow one or two total embedding calls per batch")
        self._reservations = reservations
        self._staging = staging
        self._publication = publication
        self._provider = provider
        self._call_timeout = call_timeout
        self._attempts = batch_attempts
        self._document_timeout = document_timeout

    async def ingest_batch(
        self, requests: Iterable[IngestionRequest]
    ) -> list[IngestionOutcome]:
        batch = list(islice(requests, MAX_BATCH_FILES + 1))
        if len(batch) > MAX_BATCH_FILES:
            raise ValueError("At most 16 documents per batch")
        if len({item.document_id for item in batch}) != len(batch):
            raise ValueError("Repeated logical document UUID")
        return [await self.ingest_one(item) for item in batch]

    def _check_identity(self, config: IndexConfiguration) -> None:
        expected = EmbeddingIdentity(
            config.embedding_provider,
            config.model_name,
            config.model_sha256,
            config.dimension,
        )
        try:
            actual = self._provider.identity
        except ProviderError as exc:
            raise _ProviderFailure(IngestionFailure.PROVIDER_FAILED) from exc
        if actual != expected or type(actual.dimension) is not int:
            raise _ProviderFailure(IngestionFailure.MODEL_MISMATCH)

    async def ingest_one(self, request: IngestionRequest) -> IngestionOutcome:
        """Cancellation, document deadlines and database exceptions propagate."""
        deadline = asyncio.get_running_loop().time() + self._document_timeout
        async with asyncio.timeout_at(deadline):
            return await self._ingest(request, deadline)

    async def _ingest(
        self, request: IngestionRequest, document_deadline: float
    ) -> IngestionOutcome:
        doc, config = request.document_id, request.config
        if (config.parser_name, config.parser_version) != ("pypdf", pypdf.__version__):
            return IngestionOutcome(doc, IngestionFailure.PARSER_MISMATCH)
        prepared = await asyncio.to_thread(
            prepare_pdf, request.source, config.preparation
        )
        if isinstance(prepared, PreparationFailure):
            return IngestionOutcome(doc, prepared.error)
        digest = prepared.content_sha256
        if (
            request.expected_content_sha256 is not None
            and digest != request.expected_content_sha256
        ):
            return IngestionOutcome(doc, IngestionFailure.SOURCE_CHANGED, digest)
        try:
            self._check_identity(config)
        except _ProviderFailure as exc:
            return IngestionOutcome(doc, exc.reason, digest)

        grant = await self._reservations.reserve(
            doc, prepared, config, retry=request.retry
        )
        outcome = IngestionOutcome(doc, grant.status, digest, grant.index_id)
        if grant.status != ReservationStatus.ACQUIRED:
            return outcome
        if grant.lease is None:
            raise RuntimeError("Missing acquired lease")
        target = StagingTarget(doc, grant.revision_id, grant.lease, prepared, config)
        try:
            await self._staging.begin(target)
            for start in range(0, len(prepared.chunks), MAX_BATCH):
                target = await self._store(
                    target,
                    prepared.chunks[start : start + MAX_BATCH],
                    document_deadline,
                )
            target = replace(target, lease=await self._staging.renew(target))
            self._check_identity(config)
        except _ProviderFailure as exc:
            failed = await self._reservations.mark_failed(target.lease)
            return replace(
                outcome,
                status=exc.reason if failed else IngestionFailure.STAGING_REJECTED,
            )
        except (StagingRejected, ChunkConflict):
            return replace(outcome, status=IngestionFailure.STAGING_REJECTED)

        # Never compensate a publication with an uncertain commit acknowledgment.
        try:
            result = await self._publication.publish(target)
        except PublicationRejected:
            return replace(outcome, status=IngestionFailure.PUBLICATION_REJECTED)
        return replace(outcome, status=result.status, generation=result.generation)

    async def _store(
        self,
        target: StagingTarget,
        chunks: tuple[PreparedChunk, ...],
        document_deadline: float,
    ) -> StagingTarget:
        texts = tuple(chunk.text for chunk in chunks)
        loop = asyncio.get_running_loop()
        for attempt in range(1, self._attempts + 1):
            target = replace(target, lease=await self._staging.renew(target))
            self._check_identity(target.config)
            now = loop.time()
            if now >= document_deadline:
                raise TimeoutError
            call_deadline = now + self._call_timeout
            error = None
            try:
                async with asyncio.timeout_at(call_deadline):
                    response = await self._provider.embed(texts)
            except (ProviderError, TimeoutError) as exc:
                error = exc

            # A provider may catch cancellation and either return or raise.
            # The call timeout has withdrawn its own cancellation at this point.
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError from error
            now = loop.time()
            if now >= document_deadline:
                raise TimeoutError from error
            if now >= call_deadline or isinstance(error, TimeoutError):
                raise _ProviderFailure(IngestionFailure.PROVIDER_TIMEOUT) from error
            if error is None:
                break
            if isinstance(error, TransientProviderError) and attempt < self._attempts:
                continue
            raise _ProviderFailure(IngestionFailure.PROVIDER_FAILED) from error
        self._check_identity(target.config)
        if not isinstance(response, Sequence) or len(response) != len(chunks):
            raise _ProviderFailure(IngestionFailure.INVALID_RESPONSE)
        # Isolate bad provider data from ValueError raised by database/service code.
        try:
            vectors = [_float32(vector) for vector in response]
        except (TypeError, ValueError) as exc:
            raise _ProviderFailure(IngestionFailure.INVALID_RESPONSE) from exc
        await self._staging.store_batch(target, zip(chunks, vectors, strict=True))
        return target
