"""Opt in with SENTINEL_TEST_PG17=1 and SENTINEL_TEST_KAFKA=1."""

import asyncio
import json
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from psycopg.rows import dict_row

import kafka_test_support as support
import test_alert_ingestion_postgres as ingestion
import test_alert_migration as pg

pytestmark = support.marks
server = pg.server
models = pg.models
reading = ingestion.reading
rows = ingestion.rows
broker = support.broker
topic = support.topic
produce = support.produce
database = support.database
run = support.run

MARKER = b"\xffsentinel:kafka-tombstone:v1"


@pytest.fixture
def rejections(server, database):
    with server.connect(database) as conn:

        def observe():
            with conn.cursor(row_factory=dict_row) as cursor:
                return cursor.execute(
                    "SELECT * FROM ingestion_rejections ORDER BY id"
                ).fetchall()

        yield observe


def check_rejection(rejections, record, code, payload, event_id=None):
    (row,) = rejections()
    assert row["id"] > 0 and row["rejected_at"].tzinfo is not None
    assert row == dict(
        id=row["id"],
        rejected_at=row["rejected_at"],
        source_topic=record.topic,
        source_partition=record.partition,
        source_offset=record.offset,
        error_code=code,
        event_id=event_id,
        payload_sha256=sha256(payload).hexdigest(),
    )
    return row


def encode(reading):
    return json.dumps(reading).encode()


def test_alert_ingestion(topic, produce, run, reading, rows, rejections):
    record = produce(encode(reading))

    async def scenario(sessions):
        async with support.delivery(topic, sessions) as committed:
            await committed({0: record.offset + 1})
            (original,) = rows(1)
            ingestion.assert_pending(original, reading)
            assert rejections() == []

    run(scenario)


@pytest.mark.parametrize("database", ["fresh", "migrated"], indirect=True)
def test_alert_replay_then_identity_conflict(
    topic, produce, run, reading, rows, rejections, database
):
    first = produce(encode(reading))

    async def scenario(sessions):
        async with support.delivery(topic, sessions) as committed:
            await committed({0: first.offset + 1})
            (original,) = rows(1)
            ingestion.assert_pending(original, reading)

            replay = produce(encode(reading))
            await committed({0: replay.offset + 1})
            assert rows(1) == [original]
            assert rejections() == []

            changed = encode(dict(reading, heart_rate=115))
            conflict = produce(changed)
            await committed({0: conflict.offset + 1})
            assert rows(1) == [original]
            check_rejection(
                rejections,
                conflict,
                "EVENT_ID_CONFLICT",
                changed,
                UUID(reading["event_id"]),
            )

    run(scenario)


def test_normal(topic, produce, run, reading, rows, rejections):
    normal = produce(encode(dict(reading, status="NORMAL", heart_rate=80)))

    async def scenario(sessions):
        async with support.delivery(topic, sessions) as committed:
            await committed({0: normal.offset + 1})
            assert rows(0) == rejections() == []

    run(scenario)


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (b"{", "MALFORMED_JSON"),
        (MARKER, "INVALID_ENCODING"),
        (None, "INVALID_EVENT"),
    ],
)
def test_durable_rejection(topic, produce, run, rows, rejections, value, code):
    record = produce(value)

    async def scenario(sessions):
        async with support.delivery(topic, sessions) as committed:
            await committed({0: record.offset + 1})
            assert rows(0) == []
            check_rejection(
                rejections, record, code, MARKER if value is None else value
            )

    run(scenario)


def test_replay_same_rejection(topic, produce, run, rows, rejections):
    from app.backend.services.durable_kafka_consumer import handle_record, RecordOutcome

    value = b"{"
    record = produce(value)
    # Read once without committing, so the coordinator receives the same offset.
    with topic.assigned_consumer() as reader:
        (first,) = reader.poll(timeout_ms=10000, max_records=1)[topic.partitions[0]]

    async def scenario(sessions):
        assert await handle_record(first, sessions) is RecordOutcome.ACK_ELIGIBLE
        original = check_rejection(rejections, record, "MALFORMED_JSON", value)
        assert topic.offsets() == {0: record.offset}
        async with support.delivery(topic, sessions) as committed:
            await committed({0: record.offset + 1})
            assert rejections() == [original]
            assert rows(0) == []

    run(scenario)


@pytest.mark.parametrize("topic", [2], indirect=True)
def test_independent_ordered_partitions(topic, produce, run, reading, rows, rejections):
    from app.backend.services.durable_kafka_consumer import handle_record

    events = [dict(reading, event_id=str(uuid4())) for _ in range(5)]
    first = produce(encode(events[0]), 0)
    tail = produce(encode(events[1]), 0)
    for event in events[2:]:
        other = produce(encode(event), 1)

    async def scenario(sessions):
        entered, release = asyncio.Event(), asyncio.Event()

        async def gate(record, factory):
            if record.partition == 0 and record.offset == first.offset:
                entered.set()
                await asyncio.wait_for(release.wait(), timeout=25)
            return await handle_record(record, factory)

        async with support.delivery(topic, sessions, handler=gate) as committed:
            try:
                await asyncio.wait_for(entered.wait(), timeout=10)
                await committed({0: first.offset, 1: other.offset + 1})
                assert [str(row["event_id"]) for row in rows(3)] == [
                    e["event_id"] for e in events[2:]
                ]
            finally:
                release.set()
            await committed({0: tail.offset + 1, 1: other.offset + 1})
            assert [str(row["event_id"]) for row in rows(5)] == [
                e["event_id"] for e in events[2:] + events[:2]
            ]
            assert rejections() == []

    run(scenario)


def test_seeded_tombstone_conflicts_with_marker(
    topic, produce, run, reading, rows, rejections
):
    """Hybrid: a real Kafka offset cannot hold two different values."""
    from app.backend.services.durable_kafka_consumer import handle_record, RecordOutcome
    from app.backend.services.rejection_persistence import (
        persist_rejection,
        RejectionCode,
        RejectionOutcome,
    )

    record = produce(MARKER)
    produce(encode(reading))

    async def scenario(sessions):
        outcome = await persist_rejection(
            sessions,
            source_topic=record.topic,
            source_partition=record.partition,
            source_offset=record.offset,
            error_code=RejectionCode.INVALID_EVENT,
            payload=MARKER,
        )
        assert outcome is RejectionOutcome.INSERTED
        original = check_rejection(rejections, record, "INVALID_EVENT", MARKER)
        results = asyncio.Queue()

        async def observe(raw, factory):
            result = await handle_record(raw, factory)
            results.put_nowait((raw.offset, result))
            return result

        async with support.delivery(topic, sessions, handler=observe):
            assert await asyncio.wait_for(results.get(), timeout=10) == (
                record.offset,
                RecordOutcome.REJECTION_CONFLICT,
            )
        # stop() drains the completed handler and any eligible commit before closing.
        assert results.empty()
        assert topic.offsets() == {0: record.offset}
        assert rejections() == [original]
        assert rows(0) == []

    run(scenario)
