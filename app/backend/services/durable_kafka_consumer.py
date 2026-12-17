"""Standalone handling of one raw Kafka record. No polling or offset commits."""

import json
from enum import Enum
from typing import Protocol
from uuid import UUID

from asyncpg import InterfaceError, PostgresError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.backend.services.alert_ingestion import IngestionOutcome, ingest_event
from app.backend.services.rejection_persistence import (
    RejectionCode,
    RejectionOutcome,
    persist_rejection,
)


class RawRecord(Protocol):
    """Fields used from a Kafka record with value deserialization disabled."""

    topic: str
    partition: int
    offset: int
    value: object


class RecordOutcome(Enum):
    ACK_ELIGIBLE = "ACK_ELIGIBLE"
    RETRY_DB_FAILURE = "RETRY_DB_FAILURE"
    REJECTION_CONFLICT = "REJECTION_CONFLICT"
    UNSUPPORTED_PAYLOAD = "UNSUPPORTED_PAYLOAD"

    @property
    def ack_eligible(self) -> bool:
        return self is RecordOutcome.ACK_ELIGIBLE


# Kafka null has no bytes. Fingerprint this stable marker as INVALID_EVENT.
# Empty bytes hash unchanged as MALFORMED_JSON. A real payload identical to
# the marker is INVALID_ENCODING, so the rejection metadata still differs.
_TOMBSTONE_MARKER = b"\xffsentinel:kafka-tombstone:v1"


def _reject_constant(_: str) -> None:
    # Python's JSON parser otherwise accepts NaN and infinities.
    raise ValueError("Non-JSON numeric constant")


def _decode(payload: bytes) -> dict | RejectionCode:
    try:
        decoded = payload.decode("utf-8")
    except UnicodeDecodeError:
        return RejectionCode.INVALID_ENCODING

    try:
        value = json.loads(decoded, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return RejectionCode.MALFORMED_JSON
    return value if isinstance(value, dict) else RejectionCode.INVALID_EVENT


def _event_id(data: dict) -> UUID | None:
    raw = data.get("event_id")
    if isinstance(raw, str):
        try:
            return UUID(raw)
        except ValueError:
            pass
    return None


async def handle_record(
    record: RawRecord, session_factory: async_sessionmaker[AsyncSession]
) -> RecordOutcome:
    """Determine eligibility for this record only. Cancellation propagates.

    Retry database failures with the original record. A rejection identity
    conflict or a missing raw byte representation requires intervention.
    """
    payload = record.value
    event_id = None
    if payload is None:
        payload = _TOMBSTONE_MARKER
        decoded = RejectionCode.INVALID_EVENT
    elif isinstance(payload, bytes):
        decoded = _decode(payload)
    else:
        return RecordOutcome.UNSUPPORTED_PAYLOAD

    try:
        if isinstance(decoded, dict):
            ingestion = await ingest_event(decoded, session_factory)
            if ingestion in (
                IngestionOutcome.INSERTED,
                IngestionOutcome.DUPLICATE,
                IngestionOutcome.IGNORED_NORMAL,
            ):
                return RecordOutcome.ACK_ELIGIBLE
            if ingestion is IngestionOutcome.DB_FAILURE:
                return RecordOutcome.RETRY_DB_FAILURE
            if ingestion is IngestionOutcome.INVALID_EVENT:
                code = RejectionCode.INVALID_EVENT
            elif ingestion is IngestionOutcome.CONFLICT:
                code = RejectionCode.EVENT_ID_CONFLICT
            else:
                raise RuntimeError("Unexpected ingestion outcome")
            event_id = _event_id(decoded)
        else:
            code = decoded

        rejection = await persist_rejection(
            session_factory,
            source_topic=record.topic,
            source_partition=record.partition,
            source_offset=record.offset,
            error_code=code,
            payload=payload,
            event_id=event_id,
        )
    except (SQLAlchemyError, OSError, PostgresError, InterfaceError):
        # Driver errors can escape during connection setup. Never log their text.
        return RecordOutcome.RETRY_DB_FAILURE

    if rejection in (RejectionOutcome.INSERTED, RejectionOutcome.DUPLICATE):
        return RecordOutcome.ACK_ELIGIBLE
    if rejection is RejectionOutcome.DB_FAILURE:
        return RecordOutcome.RETRY_DB_FAILURE
    if rejection is RejectionOutcome.CONFLICT:
        return RecordOutcome.REJECTION_CONFLICT
    raise RuntimeError("Unexpected rejection outcome")
