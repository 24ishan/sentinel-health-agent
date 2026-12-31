"""Separately gated PG17 verification or a temporary scripted Operations host."""

import asyncio
import getpass
import os
import secrets
import sys
import warnings
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
import test_alert_migration as pg
import test_enrichment_store_postgres as fixtures
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langchain_core.documents import Document
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_rejection_postgres import MIGRATION_002

with patch("dotenv.load_dotenv"):
    from app.backend.operations import enable_overview
    from app.backend.services.alert_enrichment import AlertEnrichment
    from app.backend.services.enrichment_store import (
        EnrichmentStore,
        Finalization,
        StoreFailure,
    )
    from app.backend.services.enrichment_worker import EnrichmentWorker, WorkerSettings
    from app.operations import ALERTS, ORIGIN, operator_key

server = pg.server
models = pg.models
migrated = pg.migrated
pytestmark = pg.pytestmark
MODE = os.getenv("SENTINEL_ATTEMPT_MODE")
DDL = (
    Path(__file__).resolve().parents[2] / "migrations/007_alert_enrichment_attempts.sql"
).read_text()


DETAIL_DDL = (
    Path(__file__).resolve().parents[2] / "migrations/008_alert_attempt_details.sql"
).read_text()


def hits():
    return [
        (Document(id=str(UUID(int=n)), page_content="synthetic fixture"), n / 10)
        for n in (1, 2)
    ]


async def rollback_checks(conn, store):
    alert_id = fixtures.seed(conn)
    # A rejected attempt insert must also roll back the parent claim.
    conn.execute(
        "ALTER TABLE alert_enrichment_attempts ADD CONSTRAINT reject_write "
        "CHECK (false) NOT VALID"
    )
    assert await store.claim() is StoreFailure.DB_FAILURE
    assert conn.execute(
        "SELECT enrichment_status,enrichment_attempts FROM clinical_alerts WHERE id=%s",
        (alert_id,),
    ).fetchone() == ("PENDING", 0)
    conn.execute("ALTER TABLE alert_enrichment_attempts DROP CONSTRAINT reject_write")
    jobs = await asyncio.gather(store.claim(), store.claim())
    assert jobs.count(None) == 1
    first = next(j for j in jobs if j is not None)
    assert first.alert_id == alert_id
    conn.execute(
        "ALTER TABLE alert_enrichment_attempts ADD CONSTRAINT reject_finish "
        "CHECK (outcome <> 'FAILED') NOT VALID"
    )
    assert (
        await store.fail(first, fixtures.ErrorCode.TIMEOUT) is StoreFailure.DB_FAILURE
    )
    assert conn.execute(
        "SELECT enrichment_status,outcome FROM clinical_alerts a "
        "JOIN alert_enrichment_attempts t ON t.alert_id=a.id WHERE a.id=%s",
        (alert_id,),
    ).fetchone() == ("PROCESSING", "INCOMPLETE")
    conn.execute("ALTER TABLE alert_enrichment_attempts DROP CONSTRAINT reject_finish")
    conn.execute(
        "ALTER TABLE alert_retrieval_hits ADD CONSTRAINT reject_second "
        "CHECK (rank <> 2) NOT VALID"
    )
    m = first.measurements
    m.context_outcome = m.retrieval_outcome = m.generation_outcome = "OK"
    m.documents, m.retrieval_ns, m.generation_ns = 2, 10, 20
    m.observe_hits(hits())
    assert await store.complete(first, "discard") is StoreFailure.DB_FAILURE
    assert conn.execute(
        "SELECT enrichment_status,outcome,ai_advice IS NULL,"
        "(SELECT count(*) FROM alert_attempt_details),"
        "(SELECT count(*) FROM alert_retrieval_hits) FROM clinical_alerts a "
        "JOIN alert_enrichment_attempts t ON t.alert_id=a.id WHERE a.id=%s",
        (alert_id,),
    ).fetchone() == ("PROCESSING", "INCOMPLETE", True, 0, 0)
    conn.execute("ALTER TABLE alert_retrieval_hits DROP CONSTRAINT reject_second")
    fixtures.expire(conn, first)
    second = await store.claim()
    assert second.attempts == 2
    assert await store.complete(first, "discard") is Finalization.OWNERSHIP_LOST
    # The locked database counter decides even with a stale count in memory.
    outcome = await store.retry(
        replace(second, attempts=1), fixtures.ErrorCode.TIMEOUT, timedelta(seconds=1)
    )
    assert outcome is Finalization.FAILED
    assert conn.execute(
        "SELECT outcome,finished_at IS NULL FROM alert_enrichment_attempts "
        "WHERE alert_id=%s ORDER BY attempt",
        (alert_id,),
    ).fetchall() == [("INTERRUPTED", True), ("FAILED", False)]


async def scripted(conn, store, sessions):
    batches = iter([[], hits()])

    async def retrieve(rate, *, observations):
        pairs = next(batches)
        observations.observe_hits(pairs)
        return [doc for doc, _ in pairs]

    async def generate(prompt, *, observations):
        observations.observe_generation(
            {"done": True, "model": "llama3.2", "eval_count": 5, "total_duration": 25}
        )
        return "synthetic output"

    backend = AsyncMock()
    backend.retrieve_guidelines.side_effect = retrieve
    backend.generate_once.side_effect = generate
    settings = WorkerSettings(max_attempts=2, retry_base=0.01, concurrency=1)
    worker = EnrichmentWorker(store, AlertEnrichment(sessions, backend), settings)
    target = fixtures.seed(conn)
    job = await store.claim()
    assert job.alert_id == target
    assert await worker._process(job) is Finalization.RETRY_PENDING
    assert conn.execute(
        "SELECT next_retry_at=retry_at,documents,generation_ns,error "
        "FROM clinical_alerts a JOIN alert_enrichment_attempts t ON a.id=t.alert_id "
        "WHERE a.id=%s",
        (target,),
    ).fetchone() == (True, 0, None, "RETRIEVAL_FAILED")
    await asyncio.sleep(0.05)
    job = await store.claim()
    assert job.alert_id == target and job.attempts == 2
    assert await worker._process(job) is Finalization.COMPLETED
    assert conn.execute(
        "SELECT enriched_at=finished_at,documents,retrieval_ns>=0,generation_ns>=0 "
        "FROM clinical_alerts a JOIN alert_enrichment_attempts t ON a.id=t.alert_id "
        "WHERE a.id=%s AND attempt=2",
        (target,),
    ).fetchone() == (True, 2, True, True)
    # Simulate an abandoned final claim without running inference.
    last = EnrichmentStore(sessions, max_attempts=1, lease_duration=fixtures.LEASE)
    await last.enable_tracing(details=True)
    abandoned = fixtures.seed(conn)
    job = await last.claim()
    assert job.alert_id == abandoned
    fixtures.expire(conn, job)
    assert await last.terminalize_exhausted(limit=1) == 1
    assert conn.execute(
        "SELECT outcome,finished_at,retrieval_ns,generation_ns "
        "FROM alert_enrichment_attempts WHERE alert_id=%s",
        (abandoned,),
    ).fetchone() == ("INTERRUPTED", None, None, None)


async def visual_host(app):
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=8000,
            access_log=False,
            proxy_headers=False,
            ws="none",
            timeout_graceful_shutdown=8,
        )
    )
    timer = asyncio.get_running_loop().call_later(
        600, setattr, server, "should_exit", True
    )
    try:
        await server.serve()
    finally:
        timer.cancel()
    assert server.started


async def scenario(server, database, models, visual):
    engine = server.engine(database)
    try:
        sessions = async_sessionmaker(engine)
        store = EnrichmentStore(
            sessions, max_attempts=2, lease_duration=timedelta(minutes=3)
        )
        with server.connect(database) as conn:
            async with asyncio.timeout(20):
                with pytest.raises(SQLAlchemyError):
                    await store.enable_tracing()
                conn.execute(MIGRATION_002)
                conn.execute(DDL)
                assert conn.execute(
                    "SELECT count(*) FROM alert_enrichment_attempts"
                ).fetchone() == (0,)
                async with engine.begin() as db:
                    await db.run_sync(models.Patient.__table__.create)
                    await db.run_sync(models.MedicalHistory.__table__.create)
                    await db.execute(
                        models.Patient.__table__.insert(),
                        {"id": "patient-a", "full_name": "Synthetic"},
                    )
                await store.enable_tracing()
                with pytest.raises(SQLAlchemyError):
                    await store.enable_tracing(details=True)
                conn.execute(DETAIL_DDL)
                await store.enable_tracing(details=True)
                if not visual:
                    await rollback_checks(conn, store)
                await scripted(conn, store, sessions)
        app = FastAPI(openapi_url=None)
        app.state.session_factory = sessions
        app.state.scripted_attempts = True
        if visual:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                enable_overview(
                    app,
                    getpass.getpass("Temporary Operations phrase: "),
                    trace_details=True,
                )
            await visual_host(app)
        else:
            phrase = secrets.token_hex(24)
            enable_overview(app, phrase, trace_details=True)
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url=ORIGIN
            ) as client:
                response = await client.get(
                    ALERTS + "/1",
                    headers={"Authorization": "Bearer " + operator_key(phrase)},
                )
                assert response.status_code == 200
                rows = response.json()["items"]
                assert [[a["outcome"] for a in r["timeline"]] for r in rows] == [
                    ["INTERRUPTED"],
                    ["RETRY_PENDING", "COMPLETED"],
                    ["INTERRUPTED", "FAILED"],
                ]
                assert response.json()["detail_reads"]
                assert "details" not in rows[0]["timeline"][0]
                assert "details" not in rows[2]["timeline"][0]
                retry, success = rows[1]["timeline"]
                assert retry["details"]["hits"] == []
                detail = success["details"]
                assert detail["eval_count"] == 5 and detail["total_duration"] == 25
                assert detail["prompt_eval_count"] is None
                assert [(h["rank"], h["cosine_distance"]) for h in detail["hits"]] == [
                    (1, 0.1),
                    (2, 0.2),
                ]
                assert "synthetic fixture" not in response.text
    finally:
        await engine.dispose()


@pytest.mark.skipif(MODE != "verify", reason="Requires attempt verification approval")
def test_transactions(server, migrated, models):
    asyncio.run(scenario(server, migrated, models, False))


@pytest.mark.skipif(
    MODE != "visual" or not sys.stdin.isatty(),
    reason="Requires separate interactive visual approval",
)
def test_visual(server, migrated, models):
    asyncio.run(scenario(server, migrated, models, True))
