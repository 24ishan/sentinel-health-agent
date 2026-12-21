"""Real graph and SQL construction, synthetic rows and transaction outcomes."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects.postgresql import asyncpg

with patch("dotenv.load_dotenv"):
    from app.backend.orchestration.contracts import (
        OutputMode,
        Scope,
        Status,
        Tool,
        Turn,
        valid_handle,
    )
    from app.backend.orchestration.conversation_store import ConversationStore
    from app.backend.orchestration.graph import Orchestrator
    from app.backend.orchestration.sessions import (
        Checkpoint,
        Conversations,
        SessionError,
    )

ALL = frozenset(Tool)
SCOPE = Scope(organization="o", principal="n", patient="p", permissions=ALL)
REQUEST = {"text": "", "calls": [{"name": Tool.PROFILE.value, "id": "t", "args": {}}]}
ANSWER = {"text": "synthetic answer", "calls": []}


class Transactions:
    """Script PostgreSQL responses, checking predicates. No database or lock simulation."""

    def __init__(self):
        self.rows = {}
        self.opens = self.closes = self.now = 0
        self.failure = None

    @asynccontextmanager
    async def __call__(self):
        self.opens += 1
        try:
            yield self
        finally:
            self.closes += 1

    async def connection(self, execution_options):
        assert execution_options == {"isolation_level": "READ COMMITTED"}

    @asynccontextmanager
    async def begin(self):
        self.pending = deepcopy(self.rows)
        self.writing = False
        yield
        if self.writing and self.failure == "rollback":
            raise RuntimeError("sensitive")
        self.rows = self.pending
        if self.writing and self.failure == "lost_ack":
            raise RuntimeError("sensitive")

    async def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        compiled = statement.compile(dialect=asyncpg.dialect())
        assert set(compiled.params) <= set(params or {})
        if sql.startswith("SET LOCAL"):
            return
        p = params
        key = p["id"]
        owner = tuple(
            p[k] for k in ("organization", "principal", "patient", "permissions")
        )
        if sql.startswith("INSERT"):
            self.pending[key] = SimpleNamespace(
                owner=owner,
                active=True,
                generation=0,
                completed_generation=0,
                history=[],
                token=None,
                expires=0,
            )
            return
        for predicate in (
            "id = :id",
            "AND active",
            "organization = :organization",
            "principal = :principal",
            "patient = :patient",
            "permissions = CAST(:permissions AS text[])",
        ):
            assert predicate in sql
        row = self.pending.get(key)
        value = None
        if row and row.active and row.owner == owner:
            if sql.startswith("SELECT"):
                value = row
            elif "active = false" in sql:
                assert "history = '{}'" in sql and "generation = generation + 1" in sql
                row.active = False
                row.history = []
                row.token = None
                row.generation += 1
                value = key
            elif "RETURNING generation" in sql:
                assert "lease_expires_at <= clock_timestamp()" in sql
                if row.token is None or row.expires <= self.now:
                    row.generation += 1
                    row.token = p["token"]
                    row.expires = self.now + p["seconds"]
                    value = row.generation
            else:
                assert "lease_expires_at > clock_timestamp()" in sql
                assert "generation = :generation AND lease_token = :token" in sql
                assert "lease_token = NULL, lease_expires_at = NULL" in sql
                if (row.token, row.generation) == (
                    p["token"],
                    p["generation"],
                ) and row.expires > self.now:
                    if "history" in p:
                        assert "completed_generation = generation" in sql
                        assert "history = CAST(:history AS text[])" in sql
                        self.writing = True
                        row.history = p["history"]
                        row.completed_generation = row.generation
                    row.token = None
                    value = key
        return Mock(
            **{
                "one_or_none.return_value": value,
                "scalar_one_or_none.return_value": value,
            }
        )


def build(db, model=None, tool=None):
    store = ConversationStore(db)
    agent = Orchestrator(
        model or AsyncMock(side_effect=[REQUEST, ANSWER]),
        tool or AsyncMock(return_value="evidence"),
        enabled=ALL,
    )
    return Conversations(agent, store)


async def denied(operation, status=Status.DENIED):
    with pytest.raises(SessionError) as error:
        await operation
    assert error.value.status == status


@pytest.mark.parametrize(
    "handle",
    [
        1,
        [],
        UUID(int=0),
        "",
        " ",
        str(uuid4()).replace("-", ""),
        "ABCDEF01-1234-4123-8123-123456789012",
        str(uuid4()) + "\n",
        str(UUID(int=0)),
    ],
)
def test_reject_before_adapter(handle):
    async def scenario():
        reader = AsyncMock()
        agent = Orchestrator(AsyncMock(), AsyncMock(), enabled=ALL, history=reader)
        store = AsyncMock()
        sessions = Conversations(agent, store)
        for run in (agent.run, sessions.run):
            result = await run(Turn("profile", handle), SCOPE)
            assert result.status == Status.DENIED
        await denied(sessions.load(SCOPE, handle))
        await denied(sessions.clear(SCOPE, handle))
        assert not store.mock_calls and not reader.mock_calls

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "change",
    [
        {"organization": "other"},
        {"principal": "other"},
        {"patient": "other"},
        {"permissions": frozenset({Tool.PROFILE})},
        {"permissions": frozenset()},
    ],
)
def test_owner_and_permissions(change):
    async def scenario():
        db = Transactions()
        c = build(db)
        h = await c.create(SCOPE)
        assert valid_handle(h)
        assert (await c.run(Turn("profile", h), SCOPE)).status == Status.SUCCESS
        other = Scope(**{**dict(SCOPE), **change})
        await denied(c.load(other, h))
        await denied(c.clear(other, h))
        assert (await c.run(Turn("profile", h), other)).status == Status.DENIED
        assert (await c.load(SCOPE, h)).history == ("profile", "synthetic answer")
        assert c.agent.model.await_count == 2
        assert db.opens == db.closes

    asyncio.run(scenario())


def test_disabled_capability_and_empty_scope():
    async def scenario():
        db = Transactions()
        h = await build(db).create(SCOPE)
        c = Conversations(
            Orchestrator(AsyncMock(), AsyncMock(), enabled=frozenset({Tool.PROFILE})),
            ConversationStore(db),
        )
        await denied(c.load(SCOPE, h))
        await denied(c.create(Scope(**{**dict(SCOPE), "permissions": frozenset()})))
        assert (await c.run(Turn("profile"), SCOPE)).status == Status.DENIED
        assert db.opens == 1

    asyncio.run(scenario())


def test_completed_history_and_full_executor_scope():
    async def scenario():
        db = Transactions()

        async def tool(invocation):
            assert db.opens == db.closes
            assert invocation.scope is SCOPE
            return "private tool observation"

        c = build(db, tool=tool)
        h = await c.create(SCOPE)
        result = await c.run(Turn("profile", h), SCOPE)
        assert result.status == Status.SUCCESS
        again = build(db)
        assert (await again.run(Turn("profile", h), SCOPE)).status == Status.SUCCESS
        prompt = again.agent.model.await_args_list[0].args[0]
        assert prompt.history == ("profile", "synthetic answer") and not hasattr(
            prompt, "scope"
        )
        assert (await again.load(SCOPE, h)) == Checkpoint(h, 2, prompt.history * 2)
        assert db.opens == db.closes

    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["clear", "cancel", "expire", "finish"])
def test_concurrent_turns(action):
    async def scenario():
        db = Transactions()
        entered, proceed = asyncio.Event(), asyncio.Event()

        async def block(_):
            entered.set()
            await proceed.wait()
            return "evidence"

        c = build(db, tool=block)
        h = await c.create(SCOPE)
        other = await c.create(SCOPE)
        pending = asyncio.create_task(c.run(Turn("profile", h), SCOPE))
        await asyncio.wait_for(entered.wait(), 1)
        assert db.opens == db.closes
        assert (await c.run(Turn("profile", h), SCOPE)).status == Status.BUSY
        assert (
            await build(db).run(Turn("profile", other), SCOPE)
        ).status == Status.SUCCESS
        if action == "clear":
            await c.clear(SCOPE, h)
            proceed.set()
            result = await pending
            assert result.status == Status.OWNERSHIP_LOST and result.text is None
            await denied(c.load(SCOPE, h))
            await denied(c.clear(SCOPE, h))
        elif action == "cancel":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert not (await c.load(SCOPE, h)).history
            assert (
                await build(db).run(Turn("profile", h), SCOPE)
            ).status == Status.SUCCESS
        elif action == "expire":
            db.now = 75
            assert (
                await build(db).run(Turn("profile", h), SCOPE)
            ).status == Status.SUCCESS
            proceed.set()
            assert (await pending).status == Status.OWNERSHIP_LOST
            assert (await c.load(SCOPE, h)).completed_generation == 2
        else:
            proceed.set()
            assert (await pending).status == Status.SUCCESS
        assert db.opens == db.closes

    asyncio.run(scenario())


def test_expiry_without_replacement_and_stale_release():
    async def scenario():
        store = ConversationStore(Transactions())
        h = await store.create(SCOPE)
        lease = await store.claim(SCOPE, h)
        store._sessions.now = 75
        await denied(
            store.publish(SCOPE, lease, "profile", "late"), Status.OWNERSHIP_LOST
        )
        current = await store.claim(SCOPE, h)
        await denied(store.release(SCOPE, lease), Status.OWNERSHIP_LOST)
        await denied(store.claim(SCOPE, h), Status.BUSY)
        await store.release(SCOPE, current)
        assert not (await store.load(SCOPE, h)).history

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["model", "rollback", "lost_ack"])
def test_previous_checkpoint_and_unknown_commit(failure, caplog):
    async def scenario():
        db = Transactions()
        c = build(db)
        h = await c.create(SCOPE)
        assert (await c.run(Turn("profile", h), SCOPE)).status == Status.SUCCESS
        previous = await c.load(SCOPE, h)
        db.failure = failure
        model = (
            AsyncMock(side_effect=RuntimeError("sensitive"))
            if failure == "model"
            else None
        )
        result = await build(db, model=model).run(Turn("profile", h), SCOPE)
        assert result.status == (
            Status.DEPENDENCY_FAILURE if model else Status.PUBLICATION_UNKNOWN
        )
        assert result.text is None and "sensitive" not in repr(result) + caplog.text
        after = await c.load(SCOPE, h)
        if failure == "lost_ack":
            assert after.history == previous.history * 2
        else:
            assert after == previous
        assert db.opens == db.closes

    asyncio.run(scenario())


def test_storage_error_redacted():
    db = Mock(side_effect=RuntimeError("sensitive"))
    with pytest.raises(SessionError) as error:
        asyncio.run(ConversationStore(db).create(SCOPE))
    assert str(error.value) == "dependency_failure"


def test_history_drops_whole_oldest_pairs():
    cp = Checkpoint(str(uuid4()), 0, ())
    for n in range(19):
        cp = Checkpoint(cp.handle, n + 1, cp.append(str(n), "a"))
    assert len(cp.history) == 32 and cp.history[:2] == ("3", "a")
    pairs = Checkpoint(cp.handle, 20, ("q", "x" * 4095)).append("q", "y" * 4095)
    assert sum(map(len, pairs)) == 8192
    assert Checkpoint(cp.handle, 21, pairs).append("q", "z" * 4096) == ("q", "z" * 4096)


def test_cancellation_before_publication_commit_preserves_previous():
    async def scenario():
        db = Transactions()
        c = build(db)
        h = await c.create(SCOPE)
        assert (await c.run(Turn("profile", h), SCOPE)).status == Status.SUCCESS
        before = await c.load(SCOPE, h)
        execute = db.execute
        updating = asyncio.Event()

        async def pause(statement, params=None):
            result = await execute(statement, params)
            if params and "history" in params:
                updating.set()
                await asyncio.Event().wait()
            return result

        db.execute = pause
        task = asyncio.create_task(build(db).run(Turn("profile", h), SCOPE))
        await asyncio.wait_for(updating.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await c.load(SCOPE, h) == before
        assert db.opens == db.closes
        # No compensating release once publication started.
        await denied(c.store.claim(SCOPE, h), Status.BUSY)

    asyncio.run(scenario())


def test_untrusted_snapshot_does_not_supply_published_history():
    async def scenario():
        from dataclasses import replace

        db = Transactions()
        store = ConversationStore(db)
        h = await store.create(SCOPE)
        lease = await store.claim(SCOPE, h)
        forged = replace(lease, checkpoint=Checkpoint(h, 99, ("injected", "data")))
        await denied(
            store.publish(SCOPE, replace(lease, token=uuid4()), "q", "a"),
            Status.OWNERSHIP_LOST,
        )
        await denied(
            store.publish(SCOPE, replace(lease, generation=2), "q", "a"),
            Status.OWNERSHIP_LOST,
        )
        await store.publish(SCOPE, forged, "profile", "ok")
        assert (await store.load(SCOPE, h)).history == ("profile", "ok")
        await denied(
            store.publish(SCOPE, lease, "profile", "repeat"), Status.OWNERSHIP_LOST
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("invalid", ["private\0data", "private\ud800", "private\udfff"])
def test_invalid_answer_releases_without_publication(invalid, caplog):
    async def scenario():
        db = Transactions()
        c = build(db)
        handle = await c.create(SCOPE)
        turn = Turn("profile", handle)
        assert (await c.run(turn, SCOPE)).status == Status.SUCCESS
        previous = await c.load(SCOPE, handle)
        c.agent.model = AsyncMock(side_effect=[REQUEST, dict(ANSWER, text=invalid)])
        with (
            patch.object(c.store, "publish", wraps=c.store.publish) as publish,
            patch.object(c.store, "release", wraps=c.store.release) as release,
        ):
            result = await c.run(turn, SCOPE)
            publish.assert_not_called()
            release.assert_awaited_once()
        assert result.status == Status.INVALID_MODEL_OUTPUT and result.text is None
        assert "private" not in repr(result) + caplog.text
        assert (await c.load(SCOPE, handle)) == previous
        assert db.rows[UUID(handle)].token is None
        assert db.opens == db.closes

    asyncio.run(scenario())


def test_invalid_history_releases_without_publication():
    from dataclasses import replace

    async def scenario():
        db = Transactions()
        c = build(db)
        handle = await c.create(SCOPE)
        turn = Turn("profile", handle)
        assert (await c.run(turn, SCOPE)).status == Status.SUCCESS
        previous = await c.load(SCOPE, handle)
        claim = c.store.claim

        async def corrupt_snapshot(scope, handle):
            lease = await claim(scope, handle)
            snapshot = replace(lease.checkpoint, history=("profile", "bad\0answer"))
            return replace(lease, checkpoint=snapshot)

        c.agent.model.reset_mock()
        c.agent.execute.reset_mock()
        with (
            patch.object(c.store, "claim", corrupt_snapshot),
            patch.object(c.store, "publish", wraps=c.store.publish) as publish,
            patch.object(c.store, "release", wraps=c.store.release) as release,
        ):
            result = await c.run(turn, SCOPE)
            publish.assert_not_called()
            release.assert_awaited_once()
        assert result.status == Status.DEPENDENCY_FAILURE and result.text is None
        c.agent.model.assert_not_called()
        c.agent.execute.assert_not_called()
        assert (await c.load(SCOPE, handle)) == previous
        assert db.rows[UUID(handle)].token is None
        assert db.opens == db.closes

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "current",
    ["different evidence", "synthetic answer / synthetic answer"],
    ids=["previous-turn-only", "ambiguous"],
)
def test_extractive_checkpoint_rejects_nonunique_evidence(current):
    async def scenario():
        db = Transactions()
        model = AsyncMock(side_effect=[REQUEST, ANSWER, REQUEST, ANSWER])
        tool = AsyncMock(side_effect=["source: synthetic answer.", current])
        agent = Orchestrator(
            model, tool, enabled=ALL, output_mode=OutputMode.EXTRACTIVE
        )
        c = Conversations(agent, ConversationStore(db))
        handle = await c.create(SCOPE)
        turn = Turn("profile", handle)
        assert (await c.run(turn, SCOPE)).status == Status.SUCCESS
        previous = await c.load(SCOPE, handle)
        assert previous.history == ("profile", ANSWER["text"])
        with (
            patch.object(c.store, "publish", wraps=c.store.publish) as publish,
            patch.object(c.store, "release", wraps=c.store.release) as release,
        ):
            outcome = await c.run(turn, SCOPE)
            publish.assert_not_called()
            release.assert_awaited_once()
        assert outcome.status == Status.INVALID_MODEL_OUTPUT and outcome.text is None
        assert outcome.tools_used == (Tool.PROFILE,)
        assert (await c.load(SCOPE, handle)) == previous
        assert db.rows[UUID(handle)].token is None
        assert db.opens == db.closes

    asyncio.run(scenario())
