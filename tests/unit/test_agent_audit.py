"""Offline turn metadata checks using synthetic graphs and scripted transactions."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, fields, replace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from tests.unit import test_agent_orchestration as graph
from tests.unit import test_agent_sessions as sessions

with patch("dotenv.load_dotenv"):
    from app.backend.orchestration.audit import TurnAudit, project_turn
    from app.backend.orchestration.contracts import (
        Outcome,
        OutputMode,
        Record,
        Status,
        Tool,
        Turn,
    )

PRIVATE = "sensitive-synthetic-content"
DENIED = Outcome(Status.DENIED, 1, 1, 1, (Record(None, "rejected"),))


def test_success_allowlist_and_immutability(caplog):
    outcome, _, _ = graph.run(
        graph.batch(graph.call()), dict(graph.ANSWER, text=PRIVATE)
    )
    assert outcome.text == PRIVATE
    key = uuid4()
    audit = project_turn(key, outcome)
    assert audit == TurnAudit(key, Status.SUCCESS, 2, 3, 1, 1, 0, 1, 0)
    assert {f.name for f in fields(audit)} == {
        "operation_id",
        "status",
        "models",
        "steps",
        "requests",
        "attempts",
        "rejected",
        "completed",
        "failed",
    }
    assert not hasattr(audit, "__dict__")
    with pytest.raises(FrozenInstanceError):
        audit.models = 0
    for value in (PRIVATE, Tool.PROFILE.value):
        assert value not in repr(audit) + caplog.text


def test_projection_never_reads_answer_or_tool():
    record = Record(Tool.PROFILE, "completed")
    outcome = Outcome(Status.SUCCESS, 2, 3, 1, (record,), PRIVATE)
    with (
        patch.object(Outcome, "text", property(lambda _: pytest.fail("read answer"))),
        patch.object(
            Record, "tool", property(lambda _: pytest.fail("read tool")), create=True
        ),
    ):
        assert project_turn(uuid4(), outcome).completed == 1


def test_denied_and_unallocated_rejections():
    denied, _, _ = graph.run(graph.batch(graph.call(Tool.HISTORY)))
    key = uuid4()
    assert project_turn(key, denied) == TurnAudit(
        key, Status.DENIED, 1, 1, 1, 0, 1, 0, 0
    )
    oversized, _, _ = graph.run(graph.batch(*[graph.call()] * 1000))
    assert not oversized.ledger
    audit = project_turn(uuid4(), oversized)
    assert audit.status is Status.BUDGET_EXHAUSTED
    assert audit.requests == audit.rejected == 1000 and audit.attempts == 0


def test_oversized_batch_after_completed_call():
    outcome, _, _ = graph.run(
        graph.batch(graph.call()), graph.batch(*[graph.call()] * 1000)
    )
    assert len(outcome.ledger) == 1
    key = uuid4()
    assert project_turn(key, outcome) == TurnAudit(
        key, Status.BUDGET_EXHAUSTED, 2, 3, 1001, 1, 1000, 1, 0
    )


def test_partial_failure_and_extractive_rejection():
    batch = graph.batch(*(graph.call(key=k) for k in "abc"))
    tool = AsyncMock(side_effect=["first", RuntimeError(PRIVATE)])
    agent = graph.Orchestrator(AsyncMock(return_value=batch), tool, enabled=graph.ALL)
    key = uuid4()
    audit = project_turn(key, asyncio.run(agent.run(Turn("profile"), graph.SCOPE)))
    assert audit == TurnAudit(key, Status.DEPENDENCY_FAILURE, 1, 2, 3, 2, 1, 1, 1)
    model = AsyncMock(
        side_effect=[graph.batch(graph.call()), dict(graph.ANSWER, text="absent")]
    )
    agent = graph.Orchestrator(
        model,
        AsyncMock(return_value=PRIVATE),
        enabled=graph.ALL,
        output_mode=OutputMode.EXTRACTIVE,
    )
    key = uuid4()
    audit = project_turn(key, asyncio.run(agent.run(Turn("profile"), graph.SCOPE)))
    assert audit == TurnAudit(key, Status.INVALID_MODEL_OUTPUT, 2, 3, 1, 1, 0, 1, 0)


@pytest.mark.parametrize("status", [Status.OWNERSHIP_LOST, Status.PUBLICATION_UNKNOWN])
def test_final_coordinator_outcome(status):
    async def scenario():
        db = sessions.Transactions()

        async def tool(_):
            if status is Status.OWNERSHIP_LOST:
                db.now = 75
            else:
                db.failure = "lost_ack"
            return PRIVATE

        coordinator = sessions.build(db, tool=tool)
        handle = await coordinator.create(sessions.SCOPE)
        outcome = await coordinator.run(Turn("profile", handle), sessions.SCOPE)
        assert outcome.status is status
        audit = project_turn(uuid4(), outcome)
        assert audit.status is status and audit.completed == 1
        assert db.opens == db.closes

    asyncio.run(scenario())


def test_independent_concurrent_operations():
    ids = [uuid4() for _ in Status]
    outcomes = [Outcome(s, 2, 3, 1, (Record(None, "completed"),)) for s in Status]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(project_turn, ids, outcomes))
    assert [(a.operation_id, a.status) for a in results] == list(zip(ids, Status))


@pytest.mark.parametrize(
    "key", [PRIVATE, str(uuid4()), UUID(int=0), UUID(int=0, version=5), None]
)
def test_invalid_correlation(key):
    with pytest.raises(ValueError, match="^Invalid turn audit metadata$"):
        project_turn(key, DENIED)


@pytest.mark.parametrize("field", ["models", "steps", "requests"])
@pytest.mark.parametrize("bad", [-1, False, True, 1.0, PRIVATE])
def test_invalid_counters(field, bad):
    with pytest.raises(ValueError, match="^Invalid turn audit metadata$"):
        project_turn(uuid4(), replace(DENIED, **{field: bad}))


@pytest.mark.parametrize(
    "bad",
    [
        None,
        PRIVATE,
        replace(DENIED, status="denied"),
        replace(DENIED, status=PRIVATE),
        replace(DENIED, steps=0),
        replace(DENIED, requests=0),
        replace(DENIED, ledger=[]),
        replace(DENIED, ledger=(PRIVATE,)),
        replace(DENIED, ledger=(Record(None, PRIVATE),)),
        replace(DENIED, ledger=(Record(None, "attempted"),)),
        replace(DENIED, ledger=(Record(None, []),)),
    ],
)
def test_invalid_metadata_is_redacted(bad, caplog):
    with pytest.raises(ValueError) as error:
        project_turn(uuid4(), bad)
    assert str(error.value) == "Invalid turn audit metadata"
    assert PRIVATE not in repr(error.value) + caplog.text


@pytest.mark.parametrize(
    "change", [{"attempts": True}, {"completed": 1}, {"rejected": 0}]
)
def test_inconsistent_summary(change):
    with pytest.raises(ValueError, match="^Invalid turn audit metadata$"):
        replace(project_turn(uuid4(), DENIED), **change)
