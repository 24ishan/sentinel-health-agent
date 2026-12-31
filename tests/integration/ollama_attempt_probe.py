"""Owner-gated one-shot rehearsal. Excluded from ordinary test discovery."""

import asyncio
import getpass
import os
import sys
import warnings
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
import test_alert_migration as pg
from test_attempts_postgres import DDL, visual_host

with patch("dotenv.load_dotenv"):
    from app.backend.operations import enable_overview
    from app.operations import operator_key
    from tests import ollama_attempt as demo

server = pg.server
models = pg.models
pytestmark = pg.pytestmark


async def prepare(engine, server, database, models):
    async with engine.begin() as db:
        identity = await db.execute(text("SELECT current_database(), current_user"))
        demo.require(tuple(identity.one()) == (database, server.user))
        await db.execute(text("CREATE EXTENSION vector"))
        await db.run_sync(models.Base.metadata.create_all, checkfirst=False)
        await db.execute(
            text(
                "CREATE TABLE public.demo_guidelines (ordinal integer PRIMARY KEY "
                "CHECK (ordinal IN (0,1)), content text NOT NULL, embedding vector(768) NOT NULL)"
            )
        )
        await db.execute(
            models.Patient.__table__.insert(),
            {"id": "simulation", "full_name": demo.PATIENT},
        )
    with server.connect(database) as observer:
        observer.execute(DDL)
        demo.require(
            observer.execute("""
            SELECT (SELECT count(*) FROM patients),
                   (SELECT count(*) FROM clinical_alerts),
                   (SELECT count(*) FROM alert_enrichment_attempts)
        """).fetchone()
            == (1, 0, 0)
        )


def reconcile(observer):
    demo.require(
        observer.execute("""
        SELECT (SELECT count(*) FROM patients),
               (SELECT count(*) FROM clinical_alerts),
               (SELECT count(*) FROM demo_guidelines),
               (SELECT count(*) FROM alert_enrichment_attempts)
    """).fetchone()
        == (1, 1, 2, 1)
    )
    result = observer.execute("""
        SELECT a.enrichment_status, a.enrichment_attempts, t.attempt, t.outcome,
               t.context_outcome, t.retrieval_outcome, t.documents, t.generation_outcome,
               t.retrieval_ns >= 0, t.generation_ns >= 0, t.finished_at=a.enriched_at,
               t.retry_at IS NULL AND a.next_retry_at IS NULL AND t.error IS NULL
        FROM clinical_alerts a JOIN alert_enrichment_attempts t ON t.alert_id=a.id
    """).fetchone()
    demo.require(
        result
        == ("COMPLETED", 1, 1, "COMPLETED", "OK", "OK", 2, "OK", True, True, True, True)
    )


async def scenario(server, models, origin, phrase):
    database = server.new_database()
    engine = server.engine(database)
    try:
        async with asyncio.timeout(200):
            await prepare(engine, server, database, models)
            sessions = async_sessionmaker(engine)
            transport = httpx.AsyncHTTPTransport(
                retries=0,
                trust_env=False,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
            )
            wire = demo.Wire(origin, transport)
            async with httpx.AsyncClient(
                transport=wire,
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(60, connect=4, write=5, pool=3),
            ) as client:
                await demo.run_once(sessions, wire, client)
            with server.connect(database) as observer:
                reconcile(observer)
        print(
            "Verified two pinned catalogs, three POSTs, two chunks and one completed attempt."
        )
        app = FastAPI(openapi_url=None)
        app.state.session_factory = sessions
        app.state.verified_ollama = True
        enable_overview(app, phrase, trace_attempts=True)
        await visual_host(app)
    finally:
        await engine.dispose()


@pytest.mark.skipif(
    not demo.permitted(os.environ) or not sys.stdin.isatty(),
    reason="Requires dedicated interactive LAN Ollama approval",
)
def test_ollama_attempt(server, models):
    try:
        origin = demo.lan_origin(os.environ["SENTINEL_ATTEMPT_ORIGIN"])
        demo.require(input("Confirm approved LAN origin exactly: ") == origin)
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            phrase = getpass.getpass(
                "Temporary Operations phrase (24–128 printable ASCII): "
            )
        operator_key(phrase)
        asyncio.run(scenario(server, models, origin, phrase))
    except Exception:
        pytest.fail(
            "Rehearsal unconfirmed. Stop and verify owned cleanup. Do not retry.",
            pytrace=False,
        )
