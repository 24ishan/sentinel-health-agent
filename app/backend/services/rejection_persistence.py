"""Persist permanent Kafka rejection metadata independently of the consumer."""

import re
from enum import Enum
from hashlib import sha256
from uuid import UUID

from asyncpg import InterfaceError, PostgresError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class RejectionCode(Enum):
    """UNKNOWN_PATIENT requires separate evidence. INVALID_EVENT alone is ambiguous."""

    MALFORMED_JSON = "MALFORMED_JSON"
    INVALID_ENCODING = "INVALID_ENCODING"
    INVALID_EVENT = "INVALID_EVENT"
    UNKNOWN_PATIENT = "UNKNOWN_PATIENT"
    EVENT_ID_CONFLICT = "EVENT_ID_CONFLICT"


class RejectionOutcome(Enum):
    INSERTED = "INSERTED"
    DUPLICATE = "DUPLICATE"
    CONFLICT = "CONFLICT"
    DB_FAILURE = "DB_FAILURE"


async def persist_rejection(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    source_topic: str,
    source_partition: int,
    source_offset: int,
    error_code: RejectionCode,
    payload: bytes,
    event_id: UUID | None = None,
) -> RejectionOutcome:
    """Fingerprint the original value bytes, including undecodable input.

    Only INSERTED and DUPLICATE confirm durable handling. Replay DB_FAILURE
    with identical inputs, including after a lost commit response. Cancellation
    propagates. Invalid caller metadata raises ValueError before opening a session.
    """
    if (
        not isinstance(source_topic, str)
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,249}", source_topic)
        or source_topic in (".", "..")
    ):
        raise ValueError("Invalid Kafka topic")
    if type(source_partition) is not int or not 0 <= source_partition < 2**31:
        raise ValueError("Invalid Kafka partition")
    if type(source_offset) is not int or not 0 <= source_offset < 2**63:
        raise ValueError("Invalid Kafka offset")
    if not isinstance(error_code, RejectionCode):
        raise ValueError("Expected a rejection code")
    if event_id is not None and not isinstance(event_id, UUID):
        raise ValueError("Expected a UUID or None")
    if not isinstance(payload, bytes):
        raise ValueError("Expected original Kafka value bytes")

    from app.backend.models import IngestionRejection

    table = IngestionRejection.__table__
    source = (table.c.source_topic, table.c.source_partition, table.c.source_offset)
    fingerprint = sha256(payload).hexdigest()
    statement = (
        insert(table)
        .values(
            source_topic=source_topic,
            source_partition=source_partition,
            source_offset=source_offset,
            event_id=event_id,
            error_code=error_code.value,
            payload_sha256=fingerprint,
        )
        .on_conflict_do_nothing(index_elements=source)
        .returning(table.c.id)
    )
    try:
        async with session_factory.begin() as session:
            if await session.scalar(statement) is not None:
                outcome = RejectionOutcome.INSERTED
            else:
                # READ COMMITTED gets a new snapshot after the winner commits.
                result = await session.execute(
                    select(
                        table.c.event_id, table.c.error_code, table.c.payload_sha256
                    ).where(
                        table.c.source_topic == source_topic,
                        table.c.source_partition == source_partition,
                        table.c.source_offset == source_offset,
                    )
                )
                stored = result.one_or_none()
                if stored is None:
                    outcome = RejectionOutcome.DB_FAILURE
                elif tuple(stored) == (event_id, error_code.value, fingerprint):
                    outcome = RejectionOutcome.DUPLICATE
                else:
                    outcome = RejectionOutcome.CONFLICT
    except (SQLAlchemyError, OSError, PostgresError, InterfaceError):
        # Connection setup can raise driver errors before SQLAlchemy wraps them.
        return RejectionOutcome.DB_FAILURE
    return outcome
