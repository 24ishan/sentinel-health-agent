"""One assembled path on the opt-in, tmpfs-only PG17 and Kafka fixtures."""

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

import kafka_test_support as support
import test_enrichment_pipeline as enrichment
import test_kafka_delivery_integration as delivery

pytestmark = support.marks
server = delivery.server
models = delivery.models
database = support.database
broker = support.broker
topic = support.topic
produce = support.produce
rows = delivery.rows
rejections = delivery.rejections
ai = enrichment.ai


def pop_application():
    # Keep native drivers loaded, but never reuse an application engine or config.
    return {
        name: sys.modules.pop(name)
        for name in list(sys.modules)
        if name in ("app", "simulator") or name.startswith("app.")
    }


@pytest.fixture
def isolated(server, database, topic):
    topic.broker.verify()
    assert topic.offsets() == {0: 0}
    with server.connect(database) as conn:
        conn.execute(
            "INSERT INTO medical_history(patient_id, notes) VALUES ('patient-a', 'fixture notes')"
        )
    env = {
        "POSTGRES_HOST": support.HOST,
        "POSTGRES_PORT": str(server.port),
        "POSTGRES_USER_NAME": server.user,
        "POSTGRES_PASSWORD": server.password,
        "POSTGRES_DB": database,
        "POSTGRES_CLINICAL_ALERTS_TABLE": "clinical_alerts",
        "KAFKA_BOOTSTRAP_SERVERS": topic.broker.endpoint,
        "KAFKA_CONSUMER_TOPIC": topic.name,
    }
    previous = pop_application()
    try:
        with patch("dotenv.load_dotenv"), patch.dict(os.environ, env, clear=True):
            from app.backend import main

            url = main.engine.url
            assert (url.host, url.port, url.database, url.username) == (
                support.HOST,
                server.port,
                database,
                server.user,
            )
            yield main.app
    finally:
        pop_application()
        sys.modules.update(previous)


@asynccontextmanager
async def running(worker, server, database, *args, **kwargs):
    """Give each in-process worker its own pool, separate from the API."""
    from app.backend import database as db

    engine = server.engine(database)
    pool = engine.pool
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    stop = asyncio.Event()
    with patch.multiple(db, engine=engine, AsyncSessionLocal=sessions):
        task = asyncio.create_task(worker(stop, *args, **kwargs))
        try:
            yield
            assert not task.done()
        finally:
            stop.set()
            await asyncio.wait_for(task, 12)
    assert engine.pool is not pool and pool.checkedout() == 0


async def wait_for(condition):
    async with asyncio.timeout(25):
        while not condition():
            await asyncio.sleep(0.05)


async def blocked_insert(conn, table, topic, offset):
    # Wait for an actual conflicting writer, not a delay after publishing.
    await wait_for(
        lambda: conn.execute(
            """SELECT 1 FROM pg_locks
               WHERE relation = %s::regclass AND NOT granted
                 AND mode = 'RowExclusiveLock'
                 AND pg_backend_pid() = ANY(pg_blocking_pids(pid))""",
            (table,),
        ).fetchone()
    )
    assert topic.offsets() == {0: offset}
    print(f"Blocked {table} insert at offset {offset}, group still at {offset}")


async def check_history(client, row):
    response = await client.get("/history")
    response.raise_for_status()
    (alert,) = response.json()
    assert alert["event_id"] == str(row["event_id"])
    for field in ("id", "patient_id", "status", "enrichment_status", "ai_advice"):
        assert alert[field] == row[field]
    print("API history", alert["enrichment_status"])


def test_controlled_activation(
    isolated, server, database, topic, produce, rows, rejections, ai
):
    import simulator
    from app.backend import enrichment_worker, ingestion_worker
    from app.backend.services.kafka_delivery import (
        KafkaDeliveryCoordinator,
        handle_record,
    )

    app = isolated
    coordinators = []
    received = []

    async def observe(record, sessions):
        received.append(record)
        return await handle_record(record, sessions)

    def coordinator(sessions, *, bootstrap_servers, topic):
        assert (bootstrap_servers, topic) == (endpoint, name)
        instance = KafkaDeliveryCoordinator(
            sessions, bootstrap_servers=bootstrap_servers, topic=topic, handler=observe
        )
        coordinators.append(instance)
        return instance

    endpoint, name = topic.broker.endpoint, topic.name

    async def ingest():
        with (
            server.connect(database) as reject,
            server.connect(database) as alert,
            reject.transaction(),
        ):
            reject.execute("LOCK TABLE ingestion_rejections IN SHARE MODE")
            with alert.transaction():
                alert.execute("LOCK TABLE clinical_alerts IN SHARE MODE")
                await asyncio.to_thread(
                    simulator.run_simulator,
                    [
                        "--bootstrap-servers",
                        endpoint,
                        "--topic",
                        name,
                        "--patient-id",
                        "patient-a",
                        "--demo",
                    ],
                )
                await blocked_insert(alert, "clinical_alerts", topic, 1)
                assert rows(0) == []
            await blocked_insert(reject, "ingestion_rejections", topic, 3)
            assert rejections() == []
            (pending,) = rows(1)
        await wait_for(lambda: topic.offsets() == {0: 4})
        return pending

    async def scenario(client):
        await app.state.rag_task
        assert app.state.rag_status == "unavailable"
        assert (await client.get("/health")).status_code == 200
        async with running(ingestion_worker.run_worker, server, database):
            pending = await ingest()
            assert [r.offset for r in received] == [0, 1, 2, 3]
            normal, critical, replay, malformed = received
            assert json.loads(normal.value)["status"] == "NORMAL"
            assert critical.value == replay.value
            assert pending["event_id"] == UUID(json.loads(critical.value)["event_id"])
            assert pending["status"] == "CRITICAL"
            assert pending["enrichment_status"] == "PENDING"
            assert pending["ai_advice"] is None and pending["enrichment_attempts"] == 0
            assert rows(1) == [pending]
            rejection = delivery.check_rejection(
                rejections, malformed, "INVALID_EVENT", malformed.value
            )
            await check_history(client, pending)

        assert topic.offsets() == {0: 4}
        assert coordinators[0].is_quiescent
        # Queue a fresh normal reading while stopped. A reset to latest would miss it.
        probe = dict(json.loads(normal.value), event_id=str(uuid4()))
        assert produce(delivery.encode(probe)).offset == 4
        received.clear()
        async with running(ingestion_worker.run_worker, server, database):
            await wait_for(lambda: topic.offsets() == {0: 5})
        assert len(coordinators) == 2 and coordinators[0] is not coordinators[1]
        assert coordinators[1].is_quiescent
        assert [r.offset for r in received] == [4]
        assert rows(1) == [pending]
        print("Restart at 4, handled only offset 4, committed 5")

        async with running(
            enrichment_worker.run_worker,
            server,
            database,
            enrichment.SETTINGS,
            rag_factory=lambda: ai,
        ):
            await wait_for(lambda: rows(1)[0]["enrichment_status"] == "COMPLETED")
        ai.initialize.assert_awaited_once()
        ai.retrieve_guidelines.assert_awaited_once_with(pending["heart_rate"])
        ai.generate_once.assert_awaited_once()
        (prompt,) = ai.generate_once.await_args.args
        assert "fixture notes" in prompt and "fixture guidance" in prompt
        ai.close.assert_awaited_once()
        (done,) = rows(1)
        immutable = enrichment.persistence.immutable
        assert immutable(done) == immutable(pending)
        assert done["ai_advice"] == enrichment.ADVICE
        assert done["enrichment_attempts"] == 1 and done["enriched_at"] is not None
        await check_history(client, done)
        assert rejections() == [rejection]

    async def run():
        with patch.object(ingestion_worker, "KafkaDeliveryCoordinator", coordinator):
            async with asyncio.timeout(90), app.router.lifespan_context(app):
                pool = app.state.engine.pool
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://synthetic"
                ) as client:
                    await scenario(client)
            assert app.state.engine.pool is not pool and pool.checkedout() == 0
            assert client.is_closed and app.state.rag_task.done()
            assert topic.offsets() == {0: 5}

    asyncio.run(run())
