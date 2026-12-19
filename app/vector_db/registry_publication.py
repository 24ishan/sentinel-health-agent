"""Atomic first publication and explicit selection of retained registry indexes."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from sqlalchemy import Row, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.vector_db.document_preparation import MAX_WINDOWS
from app.vector_db.registry_contracts import IndexStatus
from app.vector_db.registry_models import KnowledgeDocument, KnowledgeIndex
from app.vector_db.registry_reservations import _now
from app.vector_db.registry_staging import (
    StagingTarget,
    _chunk_rows,
    _manifest_complete,
    _owner,
    _target_status,
)

_DOCUMENTS = KnowledgeDocument.__table__
_INDEXES = KnowledgeIndex.__table__


class PublicationRejected(RuntimeError):
    """The requested change cannot be made under the current registry state."""


class PublicationStatus(StrEnum):
    PUBLISHED = "PUBLISHED"
    ACTIVATED = "ACTIVATED"
    ALREADY_ACTIVE = "ALREADY_ACTIVE"
    READY_INACTIVE = "READY_INACTIVE"


@dataclass(frozen=True, slots=True)
class PublicationResult:
    status: PublicationStatus
    generation: int


async def _lock_pair(
    session: AsyncSession, document_id: UUID, index_id: UUID
) -> tuple[Row, Row]:
    d = _DOCUMENTS.c
    i = _INDEXES.c
    doc = (
        await session.execute(
            select(d.active_index_id, d.publication_generation)
            .where(d.id == document_id)
            .with_for_update()
        )
    ).one_or_none()
    if doc is None:
        raise PublicationRejected("Unknown document")
    index = (
        await session.execute(
            select(
                i.status,
                i.attempts,
                i.captured_generation,
                i.lease_expires_at,
                i.expected_chunks,
                i.expected_pages,
            )
            .where(i.id == index_id, i.document_id == document_id)
            .with_for_update()
        )
    ).one_or_none()
    if index is None:
        raise PublicationRejected("Index does not belong to document")
    return doc, index


async def _switch(
    session: AsyncSession, document_id: UUID, index_id: UUID, expected: int
) -> int:
    d = _DOCUMENTS.c
    generation = await session.scalar(
        update(_DOCUMENTS)
        .where(
            d.id == document_id,
            d.publication_generation == expected,
            d.active_index_id.is_distinct_from(index_id),
        )
        .values(
            active_index_id=index_id,
            publication_generation=d.publication_generation + 1,
        )
        .returning(d.publication_generation)
    )
    if generation != expected + 1:
        raise PublicationRejected("Document generation did not advance")
    return generation


def _structurally_complete(rows: Sequence[Row], count: int, pages: int) -> bool:
    """Without the original manifest, only persisted structure can be verified."""
    if len(rows) != count or count < 1:
        return False
    for expected, (ordinal, page, start, end, content, nonzero) in enumerate(rows):
        if (
            ordinal != expected
            or not 1 <= page <= pages
            or start < 0
            or end - start != len(content)
            or not content.strip()
            or not nonzero
        ):
            return False
    return True


class RegistryPublication:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._sessions = session_factory

    async def publish(self, target: StagingTarget) -> PublicationResult:
        """Replay the same target after uncertain commit. READY is read-only here."""
        lease = target.lease
        async with self._sessions.begin() as session:
            doc, index = await _lock_pair(session, target.document_id, lease.index_id)
            generation = doc.publication_generation
            active = doc.active_index_id == lease.index_id
            if (
                index.attempts != lease.attempt
                or index.captured_generation != lease.captured_generation
            ):
                raise PublicationRejected("Stale publication attempt")

            identity = _target_status(target)
            if index.status == IndexStatus.READY:
                # The old token has been cleared. Report durable state only, even
                # if another publication or rollback has since changed the pointer.
                if (
                    generation <= index.captured_generation
                    or await session.scalar(identity) != IndexStatus.READY
                    or not await _manifest_complete(session, target)
                ):
                    raise PublicationRejected(
                        "Completed index does not match publication"
                    )
                status = (
                    PublicationStatus.ALREADY_ACTIVE
                    if active
                    else PublicationStatus.READY_INACTIVE
                )
                return PublicationResult(status, generation)

            if (
                active
                or generation != lease.captured_generation
                or await session.scalar(identity.where(*_owner(lease)))
                != IndexStatus.STAGING
            ):
                raise PublicationRejected(
                    "Invalid staging owner, identity or generation"
                )
            if not await _manifest_complete(session, target):
                raise PublicationRejected("Incomplete or conflicting manifest")

            # Check database time again after any chunk lock waits.
            i = _INDEXES.c
            ready = await session.scalar(
                update(_INDEXES)
                .where(*_owner(lease), i.status == IndexStatus.STAGING)
                .values(
                    status=IndexStatus.READY,
                    ownership_token=None,
                    lease_expires_at=None,
                )
                .returning(i.id)
            )
            if ready is None:
                raise PublicationRejected("Ownership lost during publication")
            new_generation = await _switch(
                session, target.document_id, lease.index_id, generation
            )
            if await session.scalar(select(_now())) >= index.lease_expires_at:
                raise PublicationRejected("Lease expired during pointer change")
            return PublicationResult(PublicationStatus.PUBLISHED, new_generation)

    async def activate(
        self, document_id: UUID, index_id: UUID, expected_generation: int
    ) -> PublicationResult:
        """Select a READY index, including a historical version, by explicit request."""
        if not isinstance(document_id, UUID) or not isinstance(index_id, UUID):
            raise TypeError("Explicit document and index UUIDs are required")
        if type(expected_generation) is not int or not 0 <= expected_generation < 2**63:
            raise ValueError("Expected a nonnegative bigint generation")
        async with self._sessions.begin() as session:
            doc, index = await _lock_pair(session, document_id, index_id)
            generation = doc.publication_generation
            active = doc.active_index_id == index_id
            # A replay of the immediately preceding switch can observe its result.
            if generation != expected_generation and not (
                active and generation == expected_generation + 1
            ):
                raise PublicationRejected("Stale activation generation")
            if (
                index.status != IndexStatus.READY
                or not 1 <= index.expected_chunks <= MAX_WINDOWS
            ):
                raise PublicationRejected("Expected a completed index")
            rows = await _chunk_rows(session, index_id, index.expected_chunks)
            if not _structurally_complete(
                rows, index.expected_chunks, index.expected_pages
            ):
                raise PublicationRejected("Invalid completed index structure")
            if active:
                return PublicationResult(PublicationStatus.ALREADY_ACTIVE, generation)
            new_generation = await _switch(
                session, document_id, index_id, expected_generation
            )
            return PublicationResult(PublicationStatus.ACTIVATED, new_generation)
