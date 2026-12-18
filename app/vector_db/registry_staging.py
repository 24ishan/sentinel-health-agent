"""Transactional staging for a single unpublished registry index. No model calls."""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from itertools import islice
from math import isfinite
from numbers import Real
from struct import Struct
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.vector_db.document_preparation import PreparedChunk, PreparedDocument
from app.vector_db.registry_contracts import (
    VECTOR_DIMENSION,
    IndexConfiguration,
    IndexStatus,
    RevisionIdentity,
)
from app.vector_db.registry_models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeRevision,
)
from app.vector_db.registry_reservations import IndexLease, _now, _validate

MAX_BATCH = 32
_FLOATS = Struct(f"!{VECTOR_DIMENSION}f")
_INDEXES = KnowledgeIndex.__table__
_CHUNKS = KnowledgeChunk.__table__


class StagingRejected(RuntimeError):
    """The registry no longer permits this owner, identity or operation."""


class ChunkConflict(ValueError):
    """Chunk provenance, text or vector differs at an existing ordinal."""


@dataclass(frozen=True, slots=True)
class StagingTarget:
    document_id: UUID
    revision_id: UUID
    lease: IndexLease
    prepared: PreparedDocument
    config: IndexConfiguration

    def __post_init__(self) -> None:
        RevisionIdentity(self.document_id, self.prepared.content_sha256)
        if not isinstance(self.revision_id, UUID) or not isinstance(
            self.prepared.chunks, tuple
        ):
            raise ValueError("Expected a revision UUID and immutable chunk manifest")
        _validate(self.prepared, self.config)


def _float32(values: Iterable[float]) -> tuple[float, ...]:
    """Compare exactly in pgvector's storage precision, including underflow."""
    items = list(islice(values, VECTOR_DIMENSION + 1))
    if len(items) != VECTOR_DIMENSION or any(
        isinstance(item, bool) or not isinstance(item, Real) for item in items
    ):
        raise ValueError("Expected 768 real coordinates")
    try:
        vector = _FLOATS.unpack(_FLOATS.pack(*items))
    except OverflowError as exc:
        raise ValueError("Embedding exceeds float32 range") from exc
    if not all(map(isfinite, vector)) or not any(vector):
        raise ValueError("Expected a finite, nonzero float32 embedding")
    return vector


def _batch(
    prepared: PreparedDocument, items: Iterable[tuple[PreparedChunk, Iterable[float]]]
) -> dict[int, tuple[float, ...]]:
    batch = list(islice(items, MAX_BATCH + 1))
    if not 1 <= len(batch) <= MAX_BATCH:
        raise ValueError("Expected 1 to 32 chunks")
    vectors = {}
    for chunk, values in batch:
        ordinal = chunk.ordinal
        if (
            type(ordinal) is not int
            or not 0 <= ordinal < len(prepared.chunks)
            or prepared.chunks[ordinal] != chunk
        ):
            raise ChunkConflict("Chunk differs from the prepared manifest")
        vector = _float32(values)
        if vectors.setdefault(ordinal, vector) != vector:
            raise ChunkConflict("Conflicting embeddings within batch")
    return vectors


def _owner(lease: IndexLease):
    c = _INDEXES.c
    return (
        c.id == lease.index_id,
        c.ownership_token == lease.token,
        c.attempts == lease.attempt,
        c.captured_generation == lease.captured_generation,
        c.status.in_((IndexStatus.RESERVED, IndexStatus.STAGING)),
        c.lease_expires_at > _now(),
    )


def _target_status(target: StagingTarget):
    """Select only an index matching the immutable revision and configuration."""
    i = _INDEXES.c
    r = KnowledgeRevision.__table__.c
    return (
        select(i.status)
        .select_from(_INDEXES.join(KnowledgeRevision.__table__, i.revision_id == r.id))
        .where(
            i.id == target.lease.index_id,
            i.document_id == target.document_id,
            r.id == target.revision_id,
            r.document_id == target.document_id,
            r.content_sha256 == target.prepared.content_sha256,
            i.configuration == target.config.canonical_json(),
            i.config_sha256 == target.config.fingerprint,
            i.expected_pages == target.prepared.page_count,
            i.expected_chunks == len(target.prepared.chunks),
        )
    )


async def _chunk_rows(session: AsyncSession, index_id: UUID, count: int):
    """Call only under the document and index locks. Hold rows through commit."""
    c = _CHUNKS.c
    rows = await session.execute(
        select(
            c.ordinal,
            c.page_number,
            c.start_offset,
            c.end_offset,
            c.content,
            c.embedding != [0.0] * VECTOR_DIMENSION,
        )
        .where(c.index_id == index_id)
        .order_by(c.ordinal)
        .limit(count + 1)
        .with_for_update(read=True)
    )
    return rows.all()


async def _manifest_complete(session: AsyncSession, target: StagingTarget) -> bool:
    expected = target.prepared.chunks
    actual = await _chunk_rows(session, target.lease.index_id, len(expected))
    return len(actual) == len(expected) and all(
        nonzero and PreparedChunk(ordinal, page, start, end, content) == chunk
        for (ordinal, page, start, end, content, nonzero), chunk in zip(
            actual, expected, strict=True
        )
    )


class RegistryStaging:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        lease_seconds: int = 300,
    ):
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 2**31 - 1:
            raise ValueError("Lease seconds must be a positive int32 value")
        self._sessions = session_factory
        self._duration = timedelta(seconds=lease_seconds)

    @asynccontextmanager
    async def _owned(
        self, target: StagingTarget, *, allow_reserved: bool = False
    ) -> AsyncIterator[tuple[AsyncSession, IndexStatus]]:
        lease = target.lease
        d = KnowledgeDocument.__table__.c
        i = _INDEXES.c
        async with self._sessions.begin() as session:
            doc = (
                await session.execute(
                    select(d.active_index_id, d.publication_generation)
                    .where(d.id == target.document_id)
                    .with_for_update()
                )
            ).one_or_none()
            if (
                doc is None
                or doc.active_index_id == lease.index_id
                or doc.publication_generation != lease.captured_generation
            ):
                raise StagingRejected(
                    "Missing document, active index or stale generation"
                )
            locked = await session.scalar(
                select(i.id)
                .where(i.id == lease.index_id, i.document_id == target.document_id)
                .with_for_update()
            )
            if locked is None:
                raise StagingRejected("Index does not belong to document")

            # A lock-only wait can outlast the lease. Evaluate time in a new statement.
            status = await session.scalar(_target_status(target).where(*_owner(lease)))
            if status is None or (not allow_reserved and status != IndexStatus.STAGING):
                raise StagingRejected("Invalid owner, manifest or staging state")
            yield session, status
            # Chunk writes can block too. Raise inside the transaction to undo them.
            if await session.scalar(select(i.id).where(*_owner(lease))) is None:
                raise StagingRejected("Ownership expired during staging")

    async def begin(self, target: StagingTarget) -> None:
        """Reset prior attempts exactly once per RESERVED to STAGING transition."""
        async with self._owned(target, allow_reserved=True) as (session, status):
            if status == IndexStatus.RESERVED:
                index_id = target.lease.index_id
                await session.execute(
                    delete(_CHUNKS).where(_CHUNKS.c.index_id == index_id)
                )
                await session.execute(
                    update(_INDEXES)
                    .where(_INDEXES.c.id == index_id)
                    .values(status=IndexStatus.STAGING)
                )

    async def renew(self, target: StagingTarget) -> IndexLease:
        """Extend a live reservation or staging attempt without changing its token."""
        async with self._owned(target, allow_reserved=True) as (session, _):
            expiry = _INDEXES.c.lease_expires_at
            renewed = await session.scalar(
                update(_INDEXES)
                .where(*_owner(target.lease))
                .values(lease_expires_at=func.greatest(expiry, _now() + self._duration))
                .returning(expiry)
            )
            if renewed is None:
                raise StagingRejected("Ownership expired before renewal")
            return replace(target.lease, expires_at=renewed)

    async def store_batch(
        self,
        target: StagingTarget,
        items: Iterable[tuple[PreparedChunk, Iterable[float]]],
    ) -> int:
        """Return newly inserted count. Conflicts abort the entire transaction."""
        vectors = _batch(target.prepared, items)
        rows = []
        for ordinal, vector in vectors.items():
            chunk = target.prepared.chunks[ordinal]
            rows.append(
                dict(
                    index_id=target.lease.index_id,
                    ordinal=ordinal,
                    page_number=chunk.page_number,
                    start_offset=chunk.start,
                    end_offset=chunk.end,
                    content=chunk.text,
                    embedding=vector,
                )
            )

        c = _CHUNKS.c
        async with self._owned(target) as (session, _):
            added = set(
                await session.scalars(
                    insert(_CHUNKS)
                    .values(rows)
                    .on_conflict_do_nothing(index_elements=[c.index_id, c.ordinal])
                    .returning(c.ordinal)
                )
            )
            duplicates = vectors.keys() - added
            if duplicates:
                existing = await session.execute(
                    select(_CHUNKS).where(
                        c.index_id == target.lease.index_id, c.ordinal.in_(duplicates)
                    )
                )
                for row in existing:
                    chunk = PreparedChunk(
                        row.ordinal,
                        row.page_number,
                        row.start_offset,
                        row.end_offset,
                        row.content,
                    )
                    if (
                        chunk != target.prepared.chunks[row.ordinal]
                        or tuple(row.embedding) != vectors[row.ordinal]
                    ):
                        raise ChunkConflict("Stored chunk differs from replay")
                    duplicates.remove(row.ordinal)
                if duplicates:
                    raise ChunkConflict("Missing replay rows")
            return len(added)

    async def verify_complete(self, target: StagingTarget) -> bool:
        """Compare the ordered manifest without changing publication state."""
        async with self._owned(target) as (session, _):
            return await _manifest_complete(session, target)
