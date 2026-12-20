"""Requires separate authorization. Only the verified PG17 tmpfs fixture is used."""

import asyncio
from contextlib import asynccontextmanager
from multiprocessing import get_context
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import psycopg
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

import test_alert_migration as migration

with patch("dotenv.load_dotenv"):
    from app.backend.orchestration.contracts import Scope, Status, Tool, Turn
    from app.backend.orchestration.conversation_store import ConversationStore
    from app.backend.orchestration.graph import Orchestrator
    from app.backend.orchestration.sessions import Conversations, SessionError

server = migration.server
pytestmark = migration.pytestmark
DDL = (
    Path(__file__).resolve().parents[2] / "migrations/004_agent_conversations.sql"
).read_text()
OWNER = Scope(
    organization="org",
    principal="user",
    patient="synthetic",
    permissions=frozenset(Tool),
)


@pytest.fixture
def database(server):
    name = server.new_database()
    with server.connect(name) as conn:
        conn.execute("CREATE TABLE untouched AS SELECT 1 AS marker")
        conn.execute(DDL)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert conn.execute("SELECT marker FROM untouched").fetchall() == [(1,)]
    return name


@asynccontextmanager
async def store_for(server, database):
    engine = server.engine(database)
    try:
        async with asyncio.timeout(15):
            yield ConversationStore(async_sessionmaker(engine))
    finally:
        await engine.dispose()


async def expect(status, operation):
    with pytest.raises(SessionError) as error:
        await operation
    assert error.value.status == status


def expire(server, database, handle):
    with server.connect(database) as conn:
        assert (
            conn.execute(
                """
            UPDATE public.agent_conversations
            SET lease_expires_at = clock_timestamp() - interval '1 second'
            WHERE id = %s AND lease_token IS NOT NULL
        """,
                (UUID(handle),),
            ).rowcount
            == 1
        )


def test_migration_guards_and_scope(server, database):
    async def scenario():
        async with store_for(server, database) as store:
            handle = await store.create(OWNER)
            with server.connect(database) as conn:
                for change in (
                    "principal='other'",
                    "patient='other'",
                    "organization='other'",
                    "permissions=ARRAY['other']",
                    "lease_token=gen_random_uuid()",
                ):
                    with pytest.raises(psycopg.Error):
                        conn.execute(f"UPDATE public.agent_conversations SET {change}")
            for change in (
                dict(patient="other"),
                dict(principal="other"),
                dict(organization="other"),
                dict(permissions=frozenset({Tool.PROFILE})),
            ):
                other = Scope(**{**dict(OWNER), **change})
                await expect(Status.DENIED, store.load(other, handle))
                await expect(Status.DENIED, store.claim(other, handle))
                await expect(Status.DENIED, store.clear(other, handle))
            assert not (await store.load(OWNER, handle)).history

    asyncio.run(scenario())


def test_migration_rollback(server):
    name = server.new_database()
    with server.connect(name) as conn:
        with pytest.raises(psycopg.errors.DivisionByZero):
            conn.execute(DDL.replace("COMMIT;", "SELECT 1/0; COMMIT;"))
        conn.execute("ROLLBACK")
        assert conn.execute(
            "SELECT to_regclass('public.agent_conversations')"
        ).fetchone() == (None,)
        conn.execute(DDL)


def write_and_exit(server, database, handle):
    """Fresh interpreter writes once, then exits without releasing its next claim."""

    async def scenario():
        async with store_for(server, database) as store:
            lease = await store.claim(OWNER, handle)
            await store.publish(OWNER, lease, "profile", "first")
            await store.claim(OWNER, handle)

    asyncio.run(scenario())


def test_restart_and_orphan_recovery(server, database):
    async def create():
        async with store_for(server, database) as store:
            return await store.create(OWNER)

    handle = asyncio.run(create())
    writer = get_context("spawn").Process(
        target=write_and_exit, args=(server, database, handle)
    )
    writer.start()
    try:
        writer.join(30)
        assert writer.exitcode == 0
        assert not writer.is_alive()
        print(f"Writer {writer.pid} joined with exit code 0")
    finally:
        if writer.is_alive():
            writer.kill()
            writer.join(5)
        writer.close()

    async def restart():
        async with store_for(server, database) as store:
            assert (await store.load(OWNER, handle)).history == ("profile", "first")
            await expect(Status.BUSY, store.claim(OWNER, handle))
            expire(server, database, handle)
            lease = await store.claim(OWNER, handle)
            assert lease.generation == 3 and lease.checkpoint.completed_generation == 1
            await store.release(OWNER, lease)

    asyncio.run(restart())


def test_contend_expire_and_clear(server, database):
    async def scenario():
        async with (
            store_for(server, database) as first,
            store_for(server, database) as second,
        ):
            handle = await first.create(OWNER)
            results = await asyncio.gather(
                first.claim(OWNER, handle),
                second.claim(OWNER, handle),
                return_exceptions=True,
            )
            (old,) = [r for r in results if not isinstance(r, BaseException)]
            (busy,) = [r for r in results if isinstance(r, SessionError)]
            assert busy.status == Status.BUSY
            other = await second.create(OWNER)
            await second.release(OWNER, await second.claim(OWNER, other))
            expire(server, database, handle)
            await expect(
                Status.OWNERSHIP_LOST, first.publish(OWNER, old, "profile", "late")
            )
            new = await second.claim(OWNER, handle)
            await expect(Status.OWNERSHIP_LOST, first.release(OWNER, old))
            await second.publish(OWNER, new, "profile", "current")
            stale = await first.claim(OWNER, handle)
            await second.clear(OWNER, handle)
            await expect(
                Status.OWNERSHIP_LOST, first.publish(OWNER, stale, "profile", "stale")
            )
            await expect(Status.DENIED, second.load(OWNER, handle))
            with server.connect(database) as conn:
                assert conn.execute(
                    "SELECT active,history,lease_token FROM public.agent_conversations WHERE id=%s",
                    (UUID(handle),),
                ).fetchone() == (False, [], None)
                with pytest.raises(psycopg.errors.RaiseException):
                    conn.execute(
                        "UPDATE public.agent_conversations SET active=true WHERE id=%s",
                        (UUID(handle),),
                    )

    asyncio.run(scenario())


def test_failed_publication_preserves_previous_checkpoint(server, database):
    async def scenario():
        async with store_for(server, database) as store:
            handle = await store.create(OWNER)
            await store.publish(
                OWNER, await store.claim(OWNER, handle), "profile", "first"
            )
            before = await store.load(OWNER, handle)
            lease = await store.claim(OWNER, handle)
            with server.connect(database) as conn:
                conn.execute("""
                    CREATE FUNCTION fail_publish() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        RAISE EXCEPTION 'synthetic rollback';
                    END;
                    $$;
                    CREATE CONSTRAINT TRIGGER fail_publish
                    AFTER UPDATE ON public.agent_conversations
                    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                    WHEN (OLD.completed_generation <> NEW.completed_generation)
                    EXECUTE FUNCTION fail_publish();
                """)
            await expect(
                Status.DEPENDENCY_FAILURE,
                store.publish(OWNER, lease, "profile", "lost"),
            )
            assert await store.load(OWNER, handle) == before
            await expect(Status.BUSY, store.claim(OWNER, handle))
            await store.release(OWNER, lease)

    asyncio.run(scenario())


def test_coordinator_completed_turn_failure_and_cancellation(server, database):
    async def scenario():
        histories = []
        entered = asyncio.Event()
        attempts = []

        async def model(prompt):
            if prompt.observations:
                return {"text": prompt.observations[0].result, "calls": []}
            histories.append(prompt.history)
            return {
                "text": "",
                "calls": [{"id": "one", "name": Tool.PROFILE.value, "args": {}}],
            }

        async def tool(invocation):
            attempts.append(invocation.scope)
            if len(attempts) == 2:
                raise RuntimeError("synthetic tool failure")
            if len(attempts) == 3:
                entered.set()
                await asyncio.Event().wait()
            return "synthetic profile"

        async with store_for(server, database) as store:
            first = Conversations(
                Orchestrator(model, tool, enabled=OWNER.permissions), store
            )
            handle = await first.create(OWNER)
            request = Turn("profile", handle)
            result = await first.run(request, OWNER)
            assert result.status == Status.SUCCESS
            assert result.tools_used == (Tool.PROFILE,)
            assert result.text == "synthetic profile"

        async with store_for(server, database) as fresh:
            restarted = Conversations(
                Orchestrator(model, tool, enabled=OWNER.permissions), fresh
            )
            previous = await restarted.load(OWNER, handle)
            assert previous.completed_generation == 1
            assert previous.history == ("profile", "synthetic profile")
            failed = await restarted.run(request, OWNER)
            assert failed.status == Status.DEPENDENCY_FAILURE and failed.text is None
            assert await restarted.load(OWNER, handle) == previous

            task = asyncio.create_task(restarted.run(request, OWNER))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                await expect(Status.BUSY, fresh.claim(OWNER, handle))
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert histories == [(), previous.history, previous.history]
            assert attempts == [OWNER] * 3
            # Immediate reacquisition without manipulating the expiry timestamp.
            lease = await fresh.claim(OWNER, handle)
            assert lease.generation == 4 and lease.checkpoint == previous
            await fresh.release(OWNER, lease)
            assert await restarted.load(OWNER, handle) == previous

    asyncio.run(scenario())
