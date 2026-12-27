"""Dedicated single-node runs only. Never discovered by default pytest patterns."""

import asyncio
import json
import os
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.schema import CreateSchema

from tests.integration import test_alert_migration as pg

with patch("dotenv.load_dotenv"):
    from app.backend.public_cache.catalog import Entry, utc_now
    from app.backend.public_cache.postgres import PostgresCache, entries, metadata
    from tests import cache_benchmark as bench

server = pg.server
Question = bench.Question
AXIS = (1.0,) + (0.0,) * 767


def require(condition):
    if not condition:
        raise RuntimeError("Controlled verification failed")


async def provision(engine, db, user):
    async with engine.begin() as conn:
        identity = await conn.execute(text("SELECT current_database(), current_user"))
        require(identity.one() == (db, user))
        await conn.execute(text("CREATE EXTENSION vector"))
        await conn.execute(CreateSchema(metadata.schema))
        await conn.run_sync(metadata.create_all, checkfirst=False)
        dimension = await conn.scalar(
            text(
                "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                "WHERE attrelid='sentinel_public_cache.faq'::regclass AND attname='embedding'"
            )
        )
        require(dimension == "vector(768)")
        require(await conn.scalar(select(func.count()).select_from(entries)) == 0)
        return await conn.scalar(
            text("SELECT extversion FROM pg_extension WHERE extname='vector'")
        )


def publication(profile, question, minutes):
    now = utc_now()
    return Entry(
        profile,
        question,
        bench.APPROVED[question],
        now,
        now + timedelta(minutes=minutes),
    )


async def scripted(store, profile):
    calls = []

    async def model(payload, obs):
        obs.begin()
        obs.dispatched = True
        embedding = isinstance(payload, tuple)
        obs.effective = profile.embedding if embedding else profile.generation
        calls.append(obs.effective)
        return [AXIS] if embedding else bench.APPROVED[Question(payload)].value

    faq = bench.PublicFAQ(
        store,
        profile,
        bench.Route(profile.embedding, model, profile.embedding_digest, 768),
        bench.Route(profile.generation, model, profile.generation_digest),
        min_similarity=bench.THRESHOLD,
        allow_generation=True,
    )

    async def check(q, decision, rejected=0):
        result = await faq.answer(q, deadline=asyncio.get_running_loop().time() + 20)
        require(
            result.text == bench.APPROVED[q].value
            and result.report.decision is decision
        )
        require(
            result.report.rejected_semantic == rejected
            and not result.report.storage_failed
        )

    try:
        await check(Question.OPEN, bench.Decision.MISS)
        await check(Question.OPEN, bench.Decision.EXACT)
        await check(Question.SHOW, bench.Decision.SEMANTIC)
        require(calls == [profile.embedding, profile.generation, profile.embedding])
        (match,) = await store.nearest(profile, (0.6, 0.8) + AXIS[2:])
        require(
            match.entry.question is Question.OPEN and abs(match.distance - 0.4) < 1e-5
        )
        await store.put(profile, publication(profile, Question.CLOSE, 10), AXIS)
        await check(Question.SHOW, bench.Decision.MISS, 2)
        require(calls[3:] == [profile.embedding, profile.generation])
    finally:
        async with asyncio.timeout(15):
            await faq.aclose()


async def verify_storage(engine, store, report):
    p = replace(
        bench.PROFILE,
        namespace="postcards-preview",
        embedding_digest="a" * 64,
        generation_digest="b" * 64,
    )
    await scripted(store, p)
    report["reuse_and_conflict"] = True
    q = Question.OPEN
    prior = await store.exact(p, q)
    require(prior is not None)
    newer = replace(p, revision=2)
    for other in (
        newer,
        replace(p, settings=2),
        replace(p, namespace="postcards-demo"),
    ):
        require(
            await store.exact(other, q) is None and not await store.nearest(other, AXIS)
        )
    try:
        await store.put(newer, prior, AXIS)
    except ValueError:
        pass
    else:
        raise RuntimeError("Unexpected stale publication")

    now = utc_now()
    past = dict(
        created=now - timedelta(minutes=20), expires=now - timedelta(minutes=10)
    )
    async with engine.begin() as conn:
        await conn.execute(
            update(entries).where(entries.c.variant == q.name).values(**past)
        )
    require(await store.exact(p, q) is None)
    require(all(m.entry.question is not q for m in await store.nearest(p, AXIS)))
    replacement = publication(p, q, 10)
    await store.put(p, replacement, AXIS)
    require(await store.exact(p, q) == replacement)
    report["expiry_and_isolation"] = True

    contenders = [publication(newer, q, n) for n in (5, 10)]
    async with asyncio.TaskGroup() as group:
        for row in contenders:
            group.create_task(store.put(newer, row, AXIS))
    winner = await store.exact(newer, q)
    require(winner in contenders)
    async with asyncio.TaskGroup() as group:
        for n in (20, 30):
            group.create_task(store.put(newer, publication(newer, q, n), AXIS))
    require(
        await store.exact(newer, q) == winner
        and len(await store.nearest(newer, AXIS)) == 1
    )
    report["live_ttl_preserved"] = True

    expired = [
        dict(
            namespace=p.namespace,
            revision=i,
            compatibility=replace(p, revision=i).fingerprint,
            variant=q.name,
            artifact=prior.article.name,
            embedding=AXIS,
            **past,
        )
        for i in range(100, 165)
    ]
    async with engine.begin() as conn:
        await conn.execute(entries.insert(), expired)
    count = select(func.count()).select_from(entries).where(entries.c.revision >= 100)
    for remaining in (1, 0):
        await store.purge_expired(p)
        async with engine.connect() as conn:
            require(await conn.scalar(count) == remaining)
    require(
        await store.exact(p, q) == replacement and await store.exact(newer, q) == winner
    )
    report["bounded_cleanup"] = True


async def exercise(server, db, mode, report):
    engine = server.engine(db)
    try:
        async with asyncio.timeout(120):
            report["pgvector"] = await provision(engine, db, server.user)
            require(report["pgvector"])
        store = PostgresCache(async_sessionmaker(engine, expire_on_commit=False))
        if mode == "PG":
            async with asyncio.timeout(120):
                await verify_storage(engine, store, report)
        else:
            await bench.measure(store, report)
    finally:
        checked_out = engine.pool.checkedout()
        async with asyncio.timeout(15):
            await engine.dispose()
        report["engine_disposed"] = True
        require(checked_out == 0)
        report["pool_returned"] = True


def run(request, mode):
    if not bench.enabled(os.environ, mode) or request.session.testscollected != 1:
        pytest.skip("Requires dedicated single-node authorization")
    report = {"mode": mode, "complete": False}
    try:
        if mode == "MODELS":
            bench.approved_endpoint(os.environ)
            require(bench.fingerprint() == bench.FROZEN)
        override = os.getenv("DOCKER_HOST")
        require(not override or override.startswith("unix:///"))
        require(
            pg.docker(
                "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
            ).startswith("unix:///")
        )
        require(pg.docker("image", "inspect", "--format", "{{.Id}}", pg.IMAGE))
        owned = request.getfixturevalue("server")
        db = owned.new_database()
        try:
            asyncio.run(exercise(owned, db, mode, report))
        finally:
            with owned.connect(owned.user) as observer:
                count = observer.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname=%s AND backend_type='client backend'",
                    (db,),
                ).fetchone()[0]
                require(count == 0)
            require(observer.closed)
            report["no_remaining_sessions"] = True
        report["complete"] = True
        if mode == "MODELS":
            require(report["outputs_valid"])
    except Exception:
        pytest.fail(
            "Controlled cache verification failed. Inspect sanitized report.",
            pytrace=False,
        )
    finally:
        print("CACHE_PROBE", json.dumps(report, sort_keys=True, allow_nan=False))


@pytest.mark.skipif(
    not bench.enabled(os.environ, "PG"),
    reason="Requires exclusive cache PG authorization",
)
def test_cache_postgres(request):
    run(request, "PG")


@pytest.mark.skipif(
    not bench.enabled(os.environ, "MODELS"),
    reason="Requires exclusive cache model authorization",
)
def test_cache_models(request):
    run(request, "MODELS")
