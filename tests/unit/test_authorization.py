"""Synthetic trusted host and snapshots, with real Phase 11 enforcement."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

with patch("dotenv.load_dotenv"):
    from app.backend.authorization.contracts import (
        AuthorizationSnapshot,
        EstablishedIdentity,
        Failure,
        IdentityFact,
        Membership,
        PatientGrant,
        Selection,
    )
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.contracts import Scope, Status, Tool, Turn
    from app.backend.orchestration.graph import Orchestrator


SUBJECT = EstablishedIdentity(principal="demo-a")
TARGET = {"organization": "org-a", "patient": "patient-a"}
POLICY = {
    "sample-reader": frozenset({Tool.PROFILE}),
    "sample-monitor": frozenset({Tool.PROFILE, Tool.ALERTS}),
    "sample-empty": frozenset(),
}
FACTS = AuthorizationSnapshot(
    identity=IdentityFact(principal=SUBJECT.principal, active=True),
    membership=Membership(
        principal=SUBJECT.principal,
        organization="org-a",
        active=True,
        role="sample-reader",
    ),
    grant=PatientGrant(principal=SUBJECT.principal, active=True, **TARGET),
)


def decide(reader, identity=SUBJECT, selectors=TARGET):
    service = AuthorizationService(reader, POLICY)
    return asyncio.run(service.authorize(identity, selectors=selectors))


@pytest.mark.parametrize("role", ["sample-reader", "sample-monitor"])
def test_scope_from_single_snapshot(role):
    member = FACTS.membership.model_copy(update={"role": role})
    reader = AsyncMock(return_value=FACTS.model_copy(update={"membership": member}))
    result = decide(reader)
    reader.assert_awaited_once_with(SUBJECT, Selection(**TARGET))
    assert result == Scope(principal="demo-a", **TARGET, permissions=POLICY[role])
    assert type(result.permissions) is frozenset
    with pytest.raises(ValidationError):
        result.patient = "patient-b"


@pytest.mark.parametrize(
    "identity",
    [
        None,
        "demo-a",
        {"principal": "demo-a"},
        SUBJECT.model_copy(update={"principal": ""}),
    ],
)
def test_missing_or_untrusted_identity(identity):
    reader = AsyncMock()
    assert decide(reader, identity) is Failure.DENIED
    reader.assert_not_awaited()


@pytest.mark.parametrize(
    "override",
    [
        {"identity": SUBJECT},
        {"principal": "demo-a"},
        {"role": "sample-monitor"},
        {"permissions": [Tool.ALERTS]},
        {"active": True},
        {"patient_id": "other"},
        {"organization": None},
        {"patient": 123},
        {"patient": " patient-a"},
        {"organization": "org-a\x00"},
        {"patient": "p" * 129},
    ],
)
def test_reject_untrusted_selectors_before_lookup(override):
    reader = AsyncMock()
    assert decide(reader, selectors={**TARGET, **override}) is Failure.DENIED
    reader.assert_not_awaited()


@pytest.mark.parametrize("part", ["identity", "membership", "grant"])
@pytest.mark.parametrize(
    "change",
    [
        None,
        {"active": False},
        {"active": 1},
        {"active": "true"},
        {"principal": "demo-b"},
        {"principal": None},
        {"permissions": frozenset(Tool)},
    ],
)
def test_missing_inactive_forged_and_malformed_facts(part, change):
    # Exercise revalidation even when a provider bypasses normal construction.
    record = None if change is None else getattr(FACTS, part).model_copy(update=change)
    snapshot = FACTS.model_copy(update={part: record})
    assert decide(AsyncMock(return_value=snapshot)) is Failure.DENIED


@pytest.mark.parametrize(
    "part,change",
    [
        ("membership", {"role": "unknown"}),
        ("membership", {"role": "sample-empty"}),
        ("membership", {"role": "SAMPLE-READER"}),
        ("membership", {"organization": "org-b"}),
        ("grant", {"organization": "org-b"}),
        ("grant", {"patient": "patient-b"}),
    ],
)
def test_unknown_role_no_capabilities_or_inconsistent_target(part, change):
    record = getattr(FACTS, part).model_copy(update=change)
    assert (
        decide(AsyncMock(return_value=FACTS.model_copy(update={part: record})))
        is Failure.DENIED
    )


@pytest.mark.parametrize(
    "identity,target",
    [
        (EstablishedIdentity(principal="demo-b"), TARGET),
        (SUBJECT, dict(TARGET, organization="org-b")),
        (SUBJECT, dict(TARGET, patient="patient-b")),
    ],
)
def test_internally_consistent_snapshot_for_wrong_request(identity, target):
    assert decide(AsyncMock(return_value=FACTS), identity, target) is Failure.DENIED


def test_recheck_on_each_decision_and_snapshot_trusted_policy():
    async def scenario():
        reader = AsyncMock(side_effect=[FACTS, None, FACTS.model_dump()])
        policy = POLICY.copy()
        service = AuthorizationService(reader, policy)
        policy["sample-reader"] = frozenset(Tool)
        result = await service.authorize(SUBJECT, selectors=TARGET)
        assert result.permissions == frozenset({Tool.PROFILE})
        for _ in range(2):
            assert await service.authorize(SUBJECT, selectors=TARGET) is Failure.DENIED
        assert reader.await_count == 3

    asyncio.run(scenario())


def test_policy_rejects_raw_tool_strings():
    with pytest.raises(ValidationError):
        AuthorizationService(
            AsyncMock(), {"sample-reader": frozenset({Tool.PROFILE.value})}
        )


@pytest.mark.parametrize(
    "error", [TimeoutError("sensitive"), RuntimeError("sensitive")]
)
def test_dependency_failure(error, caplog):
    result = decide(AsyncMock(side_effect=error))
    assert result is Failure.DEPENDENCY_FAILURE
    assert "sensitive" not in caplog.text + repr(result)


@pytest.mark.parametrize("behavior", ["propagate", "return", "raise"])
def test_cancel_during_snapshot_read(behavior):
    async def scenario():
        started = asyncio.Event()

        async def read(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if behavior == "return":
                    return FACTS
                if behavior == "raise":
                    raise RuntimeError("sensitive")
                raise

        service = AuthorizationService(read, POLICY)
        task = asyncio.create_task(service.authorize(SUBJECT, selectors=TARGET))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "command,tool,args,expected",
    [
        ("profile", Tool.PROFILE, {}, Status.SUCCESS),
        ("history", Tool.HISTORY, {}, Status.DENIED),
        ("summary", Tool.HISTORY, {}, Status.DENIED),
        ("summary", Tool.PROFILE, {"patient": "patient-b"}, Status.DENIED),
        ("summary", Tool.PROFILE, {"principal": "demo-a"}, Status.DENIED),
        (
            "summary",
            Tool.PROFILE,
            {"permissions": ["get_medical_history"]},
            Status.DENIED,
        ),
        ("summary", Tool.PROFILE, {"role": "sample-monitor"}, Status.DENIED),
    ],
)
def test_phase_11_enforces_derived_scope(command, tool, args, expected):
    scope = decide(AsyncMock(return_value=FACTS))
    assert isinstance(scope, Scope)
    request = {"text": "", "calls": [{"id": "one", "name": tool.value, "args": args}]}
    model = AsyncMock(side_effect=[request, {"text": "answer", "calls": []}])
    execute = AsyncMock(return_value="synthetic observation")
    agent = Orchestrator(model, execute, enabled=frozenset(Tool))
    result = asyncio.run(agent.run(Turn(command), scope))
    assert result.status == expected
    if command == "history":
        model.assert_not_awaited()
    else:
        assert model.await_args_list[0].args[0].allowed == frozenset({Tool.PROFILE})
    if expected == Status.SUCCESS:
        execute.assert_awaited_once()
        assert execute.await_args.args[0].scope is scope
        assert result.tools_used == (Tool.PROFILE,)
    else:
        execute.assert_not_awaited()
        assert not result.tools_used


def test_pending_cancellation_prevents_lookup():
    reader = AsyncMock(return_value=FACTS)

    async def scenario():
        service = AuthorizationService(reader, POLICY)
        asyncio.current_task().cancel()
        await service.authorize(SUBJECT, selectors=TARGET)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scenario())
    reader.assert_not_awaited()


def test_concurrent_decisions_use_independent_snapshots():
    async def scenario():
        other = EstablishedIdentity(principal="demo-b")
        target = dict(organization="org-b", patient="patient-b")
        second = AuthorizationSnapshot(
            identity=IdentityFact(principal="demo-b", active=True),
            membership=Membership(
                principal="demo-b",
                organization="org-b",
                role="sample-monitor",
                active=True,
            ),
            grant=PatientGrant(principal="demo-b", **target, active=True),
        )
        barrier = asyncio.Barrier(2)

        async def read(identity, selection):
            await barrier.wait()
            return FACTS if identity == SUBJECT else second

        service = AuthorizationService(read, POLICY)
        a, b = await asyncio.wait_for(
            asyncio.gather(
                service.authorize(SUBJECT, selectors=TARGET),
                service.authorize(other, selectors=target),
            ),
            2,
        )
        assert a == Scope(
            principal="demo-a", **TARGET, permissions=POLICY["sample-reader"]
        )
        assert b == Scope(
            principal="demo-b", **target, permissions=POLICY["sample-monitor"]
        )

    asyncio.run(scenario())
