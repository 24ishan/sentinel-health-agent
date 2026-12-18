"""Short READ COMMITTED reservations over the standalone knowledge registry."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import Row, DateTime, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.vector_db.document_preparation import MAX_WINDOWS, PreparedDocument
from app.vector_db.registry_contracts import (
    IndexConfiguration,
    IndexStatus,
    RevisionIdentity,
)
from app.vector_db.registry_models import (
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeRevision,
)


class ReservationStatus(StrEnum):
    ACQUIRED = "ACQUIRED"
    IN_PROGRESS = "IN_PROGRESS"
    ALREADY_ACTIVE = "ALREADY_ACTIVE"
    COMPLETED_INACTIVE = "COMPLETED_INACTIVE"
    RETRY_REQUIRED = "RETRY_REQUIRED"
    EXHAUSTED = "EXHAUSTED"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True, slots=True)
class IndexLease:
    index_id: UUID
    attempt: int
    captured_generation: int
    expires_at: datetime
    token: UUID = field(repr=False)


@dataclass(frozen=True, slots=True)
class Reservation:
    status: ReservationStatus
    revision_id: UUID
    index_id: UUID
    lease: IndexLease | None = None


def _validate(prepared: PreparedDocument, config: IndexConfiguration) -> None:
    if (
        not isinstance(config, IndexConfiguration)
        or prepared.config != config.preparation
    ):
        raise ValueError("Index configuration must match the prepared document")
    name = prepared.source_name
    if not name.strip() or any(c in name for c in ("/", "\\", "\x00")):
        raise ValueError("Expected an original source basename")
    name.encode("utf-8")
    if (
        type(prepared.page_count) is not int
        or not 1 <= prepared.page_count <= 2**31 - 1
        or not 1 <= len(prepared.chunks) <= MAX_WINDOWS
    ):
        raise ValueError("Invalid page or chunk count")
    for ordinal, chunk in enumerate(prepared.chunks):
        if (
            type(chunk.ordinal) is not int
            or chunk.ordinal != ordinal
            or type(chunk.page_number) is not int
            or not 1 <= chunk.page_number <= prepared.page_count
            or type(chunk.start) is not int
            or type(chunk.end) is not int
            or not 0 <= chunk.start < chunk.end <= 2**31 - 1
            or chunk.end - chunk.start != len(chunk.text)
            or len(chunk.text) > config.preparation.chunk_size
            or not chunk.text.strip()
            or "\x00" in chunk.text
        ):
            raise ValueError("Invalid prepared chunk")


def _now():
    return func.clock_timestamp(type_=DateTime(timezone=True))


async def _resolve_document(
    session: AsyncSession, identity: RevisionIdentity, source_name: str
) -> tuple[Row, UUID]:
    """Lock the document before touching its revisions or indexes."""
    documents = KnowledgeDocument.__table__
    revisions = KnowledgeRevision.__table__
    document_id = identity.document_id
    await session.execute(
        insert(documents)
        .values(id=document_id, display_name=source_name)
        .on_conflict_do_nothing(index_elements=[documents.c.id])
    )
    # A separate statement sees the winner of a concurrent insert.
    doc = (
        await session.execute(
            select(documents.c.active_index_id, documents.c.publication_generation)
            .where(documents.c.id == document_id)
            .with_for_update()
        )
    ).one()
    revision_id = await session.scalar(
        insert(revisions)
        .values(
            id=uuid4(),
            document_id=document_id,
            content_sha256=identity.content_sha256,
            source_name=source_name,
        )
        .on_conflict_do_nothing(constraint="uq_revisions_content")
        .returning(revisions.c.id)
    )
    if revision_id is None:
        revision_id = (
            await session.execute(
                select(revisions.c.id).where(
                    revisions.c.document_id == document_id,
                    revisions.c.content_sha256 == identity.content_sha256,
                )
            )
        ).scalar_one()

    return doc, revision_id


class RegistryReservations:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        lease_seconds: int = 300,
        max_attempts: int = 3,
    ) -> None:
        for value in (lease_seconds, max_attempts):
            if type(value) is not int or not 1 <= value <= 2**31 - 1:
                raise ValueError(
                    "Lease seconds and attempt limit must be positive int32 values"
                )
        self._sessions = session_factory
        self._duration = timedelta(seconds=lease_seconds)
        self._max_attempts = max_attempts

    async def reserve(
        self,
        document_id: UUID,
        prepared: PreparedDocument,
        config: IndexConfiguration,
        *,
        retry: bool = False,
    ) -> Reservation:
        """Grant only after commit. On uncertain commit, replay without retry."""
        if type(retry) is not bool:
            raise TypeError("retry must be a boolean")
        identity = RevisionIdentity(document_id, prepared.content_sha256)
        _validate(prepared, config)
        canonical, fingerprint = config.canonical_json(), config.fingerprint
        indexes = KnowledgeIndex.__table__
        c = indexes.c

        async with self._sessions.begin() as session:
            doc, revision_id = await _resolve_document(
                session, identity, prepared.source_name
            )
            token = uuid4()
            ownership = dict(
                status=IndexStatus.RESERVED,
                ownership_token=token,
                lease_expires_at=_now() + self._duration,
            )
            granted = (c.id, c.attempts, c.captured_generation, c.lease_expires_at)
            row = (
                await session.execute(
                    insert(indexes)
                    .values(
                        id=uuid4(),
                        document_id=document_id,
                        revision_id=revision_id,
                        configuration=canonical,
                        config_sha256=fingerprint,
                        expected_pages=prepared.page_count,
                        expected_chunks=len(prepared.chunks),
                        captured_generation=doc.publication_generation,
                        **ownership,
                    )
                    .on_conflict_do_nothing(constraint="uq_indexes_config")
                    .returning(*granted)
                )
            ).one_or_none()
            if row is None:
                # Never load the current owner's token. Read time only after the lock.
                current = (
                    await session.execute(
                        select(
                            *granted,
                            c.configuration,
                            c.expected_pages,
                            c.expected_chunks,
                            c.status,
                        )
                        .where(
                            c.revision_id == revision_id, c.config_sha256 == fingerprint
                        )
                        .with_for_update()
                    )
                ).one()
                status = self._classify(
                    current,
                    doc,
                    prepared,
                    canonical,
                    retry,
                    await session.scalar(select(_now())),
                )
                if status != ReservationStatus.ACQUIRED:
                    return Reservation(status, revision_id, current.id)
                # Both locks remain held. Preserve the original generation and chunks.
                row = (
                    await session.execute(
                        update(indexes)
                        .where(c.id == current.id)
                        .values(attempts=c.attempts + 1, **ownership)
                        .returning(*granted)
                    )
                ).one()
            lease = IndexLease(
                row.id,
                row.attempts,
                row.captured_generation,
                row.lease_expires_at,
                token,
            )
            return Reservation(ReservationStatus.ACQUIRED, revision_id, row.id, lease)

    def _classify(
        self,
        current: Row,
        doc: Row,
        prepared: PreparedDocument,
        canonical: str,
        retry: bool,
        now: datetime,
    ) -> ReservationStatus:
        """Called after both locks, with a fresh database timestamp."""
        active = doc.active_index_id == current.id
        if (
            current.configuration != canonical
            or current.expected_pages != prepared.page_count
            or current.expected_chunks != len(prepared.chunks)
        ):
            return ReservationStatus.CONFLICT
        if current.status == IndexStatus.READY:
            return (
                ReservationStatus.ALREADY_ACTIVE
                if active
                else ReservationStatus.COMPLETED_INACTIVE
            )
        if active or current.captured_generation != doc.publication_generation:
            return ReservationStatus.CONFLICT
        if current.status != IndexStatus.FAILED and current.lease_expires_at > now:
            return ReservationStatus.IN_PROGRESS
        if current.attempts >= self._max_attempts:
            return ReservationStatus.EXHAUSTED
        return ReservationStatus.ACQUIRED if retry else ReservationStatus.RETRY_REQUIRED

    async def mark_failed(self, lease: IndexLease) -> bool:
        """Return False on ownership loss. Never clear staged chunks."""
        indexes = KnowledgeIndex.__table__
        c = indexes.c
        owner = (
            c.id == lease.index_id,
            c.attempts == lease.attempt,
            c.ownership_token == lease.token,
            c.status.in_((IndexStatus.RESERVED, IndexStatus.STAGING)),
        )
        async with self._sessions.begin() as session:
            # A lock-only blocker could outlast the lease without changing the row.
            locked = await session.scalar(select(c.id).where(*owner).with_for_update())
            if locked is None:
                return False
            failed = await session.scalar(
                update(indexes)
                .where(*owner, c.lease_expires_at > _now())
                .values(
                    status=IndexStatus.FAILED,
                    ownership_token=None,
                    lease_expires_at=None,
                )
                .returning(c.id)
            )
            return failed is not None
