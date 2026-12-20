"""Actual LangGraph, synthetic dependencies, no application configuration."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

with patch("dotenv.load_dotenv"):
    from app.backend.orchestration.contracts import (
        Invocation,
        Limits,
        Scope,
        Status,
        Tool,
        Turn,
    )
    from app.backend.orchestration.graph import Orchestrator

A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
ALL = frozenset(Tool)
SCOPE = Scope(organization="o", principal="n", patient="p", permissions=ALL)
ANSWER = {"text": "synthetic", "calls": []}


def call(name=Tool.PROFILE, key="a", **args):
    return {"name": str(name), "id": key, "args": args}


def batch(*calls):
    return {"text": "", "calls": list(calls)}


def run(*outputs, message="profile", enabled=ALL, scope=SCOPE, **limits):
    model = AsyncMock(side_effect=outputs)
    tool = AsyncMock(return_value="result")
    agent = Orchestrator(model, tool, enabled=enabled, limits=Limits(**limits))
    result = asyncio.run(agent.run(Turn(message), scope))
    assert result.models == model.await_count
    assert result.attempts == tool.await_count
    return result, model, tool


@pytest.mark.parametrize(
    "command,allowed",
    [
        (" PROFILE ", {Tool.PROFILE}),
        ("history", {Tool.HISTORY}),
        ("Recent   alerts", {Tool.ALERTS}),
        ("summary", ALL),
    ],
)
def test_routes(command, allowed):
    name = sorted(allowed)[0]
    r, m, t = run(batch(call(name)), ANSWER, message=command)
    assert r.status == Status.SUCCESS and r.text == "synthetic"
    assert m.await_args_list[0].args[0].allowed == allowed
    t.assert_awaited_once_with(
        Invocation(name, SCOPE, 5 if name == Tool.ALERTS else None)
    )
    assert r.tools_used == (name,)


@pytest.mark.parametrize(
    "msg,status",
    [
        ("help", Status.CLARIFICATION_REQUIRED),
        ("", Status.CLARIFICATION_REQUIRED),
        ("knowledge", Status.UNSUPPORTED),
        ("profile for another patient", Status.UNSUPPORTED),
        ("x" * 1025, Status.BUDGET_EXHAUSTED),
    ],
)
def test_no_dispatch(msg, status):
    r, _, _ = run(message=msg)
    assert r.status == status and r.models == r.attempts == 0


def test_scope():
    scope = Scope(
        organization="o",
        principal="n",
        patient="p",
        permissions=frozenset({Tool.HISTORY}),
    )
    with pytest.raises(ValidationError):
        scope.patient = "x"
    assert run(scope=scope)[0].status == Status.DENIED
    assert run(enabled=frozenset())[0].status == Status.DENIED
    for options in ({"scope": scope}, {"enabled": scope.permissions}):
        r, m, _ = run(batch(call()), message="summary", **options)
        assert m.await_args.args[0].allowed == scope.permissions
        assert r.status == Status.DENIED and not r.attempts


@pytest.mark.parametrize(
    "bad,status",
    [
        (call("unknown", "b"), Status.DENIED),
        (call(Tool.HISTORY, "b"), Status.DENIED),
        (call(key="b", patient_id="p"), Status.DENIED),
        (call(key="b", extra=True), Status.DENIED),
        (call(), Status.INVALID_MODEL_OUTPUT),
        (call(key=1), Status.INVALID_MODEL_OUTPUT),
        (call(key=""), Status.INVALID_MODEL_OUTPUT),
        (call(key="a b"), Status.INVALID_MODEL_OUTPUT),
        ({"name": "bad", "id": "b", "args": []}, Status.INVALID_MODEL_OUTPUT),
    ],
)
def test_batch_rejected_before_dispatch(bad, status):
    r, _, _ = run(batch(call(), bad))
    assert r.status == status and r.requests == 2
    assert [record.status for record in r.ledger] == ["rejected"] * 2
    assert not r.tools_used and not r.attempts


@pytest.mark.parametrize("limit", [True, 0, -1, 21, "2", None, 1.5])
def test_strict_limit(limit):
    r, _, _ = run(batch(call(Tool.ALERTS, limit=limit)), message="recent alerts")
    assert r.status == Status.INVALID_MODEL_OUTPUT and not r.attempts


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        ANSWER,
        {"text": 3, "calls": []},
        {"text": "x", "calls": [call()]},
        {"text": "", "calls": "bad"},
        batch(None),
        {"text": "x" * 4097, "calls": []},
        dict(ANSWER, extra=True),
    ],
)
def test_invalid_output_or_missing_evidence(data):
    r, _, _ = run(data)
    assert r.status == Status.INVALID_MODEL_OUTPUT and r.text is None


@pytest.mark.parametrize("limits", [{"models": 1}, {"steps": 2}, {"tools": 1}])
def test_reserve_before_dispatch(limits):
    r, _, _ = run(batch(call(), call(key="b")), **limits)
    assert r.status == Status.BUDGET_EXHAUSTED and r.attempts == 0


def test_exact_boundary_and_repeats():
    a, b, c, d = [call(key=k) for k in "abcd"]
    r, _, _ = run(batch(a, b), batch(c, d), ANSWER, steps=5)
    assert (r.models, r.steps, r.requests, r.attempts) == (3, 5, 4, 4)
    assert r.tools_used == (Tool.PROFILE,) * 4 and r.status == Status.SUCCESS
    for limits in ({"steps": 4}, {"tools": 3}, {"models": 2}):
        r, _, _ = run(batch(a, b), batch(c, d), **limits)
        assert r.status == Status.BUDGET_EXHAUSTED and r.attempts == 2
    r, _, _ = run(batch(a), batch(a))
    assert r.status == Status.INVALID_MODEL_OUTPUT and r.attempts == 1


@pytest.mark.parametrize(
    "option",
    [
        {"steps": 0},
        {"models": True},
        {"tools": 1.2},
        {"overall_seconds": -1},
        {"model_seconds": float("nan")},
        {"tool_seconds": float("inf")},
    ],
)
def test_limits(option):
    with pytest.raises(ValidationError):
        Limits(**option)


def test_failures(caplog):
    error = RuntimeError("private")
    r, _, _ = run(error)
    assert r.status == Status.DEPENDENCY_FAILURE and r.models == 1
    for output, status in [
        (error, Status.DEPENDENCY_FAILURE),
        ("", Status.DEPENDENCY_FAILURE),
        ("x" * 4097, Status.BUDGET_EXHAUSTED),
    ]:
        model = AsyncMock(return_value=batch(call(), call(key="b")))
        tool = AsyncMock(side_effect=[output])
        agent = Orchestrator(model, tool, enabled=ALL)
        r = asyncio.run(agent.run(Turn("profile"), SCOPE))
        assert r.status == status and r.attempts == r.models == 1
        assert [i.status for i in r.ledger] == ["failed", "rejected"]
        assert not r.tools_used and "private" not in repr(r)
    assert "private" not in caplog.text


@pytest.mark.parametrize("where", ["model", "tool", "history"])
@pytest.mark.parametrize("cancel", [False, True])
def test_interrupt(where, cancel):
    async def scenario():
        started = asyncio.Event()

        async def block(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return {"model": batch(call()), "tool": "late", "history": ()}[where]

        model = AsyncMock(return_value=batch(call(), call(key="b")))
        tool = AsyncMock(return_value="result")
        history = AsyncMock(return_value=())
        {"model": model, "tool": tool, "history": history}[where].side_effect = block
        duration = 5.0 if cancel else 0.03
        key = {
            "model": "model_seconds",
            "tool": "tool_seconds",
            "history": "overall_seconds",
        }[where]
        agent = Orchestrator(
            model, tool, enabled=ALL, history=history, limits=Limits(**{key: duration})
        )
        task = asyncio.create_task(agent.run(Turn("profile", A), SCOPE))
        await asyncio.wait_for(started.wait(), 1)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            r = await asyncio.wait_for(task, 1)
            assert r.status == Status.BUDGET_EXHAUSTED
        assert model.await_count == int(where != "history")
        assert tool.await_count == int(where == "tool")

    asyncio.run(scenario())


def test_concurrent_turns_and_history():
    async def scenario():
        barrier = asyncio.Barrier(2)

        async def model(prompt):
            if not prompt.observations:
                return batch(call(next(iter(prompt.allowed))))
            return {"text": prompt.observations[0].result, "calls": []}

        async def tool(invocation):
            await barrier.wait()
            return invocation.patient

        reader = AsyncMock(return_value=("previous get_recent_alerts",))
        agent = Orchestrator(model, tool, enabled=ALL, history=reader)
        other = Scope(organization="o", principal="b", patient="q", permissions=ALL)
        a, b = await asyncio.wait_for(
            asyncio.gather(
                agent.run(Turn("profile", A), SCOPE),
                agent.run(Turn("history", B), other),
            ),
            2,
        )
        assert (a.text, b.text) == ("p", "q")
        assert a.tools_used == (Tool.PROFILE,) and b.tools_used == (Tool.HISTORY,)
        reader.assert_any_await(other, B)
        reader.return_value = ("x" * 16385,)
        r = await agent.run(Turn("history", B), other)
        assert r.status == Status.BUDGET_EXHAUSTED and not r.models
        reader.return_value = None
        assert (await agent.run(Turn("history", A), other)).status == Status.DENIED

    asyncio.run(scenario())


def test_oversized_batch_accounted_without_unbounded_ledger():
    r, _, _ = run(batch(*[call(key=str(i)) for i in range(1000)]))
    assert r.status == Status.BUDGET_EXHAUSTED
    assert r.requests == r.rejected == 1000 and not r.ledger


def test_failure_after_success_stops_batch():
    model = AsyncMock(return_value=batch(call(), call(key="b"), call(key="c")))
    tool = AsyncMock(side_effect=["first", RuntimeError("private")])
    agent = Orchestrator(model, tool, enabled=ALL)
    r = asyncio.run(agent.run(Turn("profile"), SCOPE))
    assert r.status == Status.DEPENDENCY_FAILURE
    assert (r.models, r.requests, r.attempts, r.rejected) == (1, 3, 2, 1)
    assert r.tools_used == (Tool.PROFILE,)
    assert [i.status for i in r.ledger] == ["completed", "failed", "rejected"]


def test_history_is_not_current_evidence():
    model = AsyncMock(return_value=ANSWER)
    reader = AsyncMock(return_value=("previous result",))
    agent = Orchestrator(model, AsyncMock(), enabled=ALL, history=reader)
    r = asyncio.run(agent.run(Turn("profile", A), SCOPE))
    assert r.status == Status.INVALID_MODEL_OUTPUT and not r.tools_used


def test_owner_cancelled_during_first_tool():
    async def scenario():
        owner = asyncio.current_task()

        async def execute(_):
            owner.cancel()
            return "late"

        tool = AsyncMock(side_effect=execute)
        model = AsyncMock(return_value=batch(call(), call(key="b")))
        try:
            await Orchestrator(model, tool, enabled=ALL).run(Turn("profile"), SCOPE)
        finally:
            assert model.await_count == tool.await_count == 1

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scenario())


def test_dependency_timeout_is_not_application_deadline():
    r, _, _ = run(TimeoutError("private"))
    assert r.status == Status.DEPENDENCY_FAILURE and r.models == 1
