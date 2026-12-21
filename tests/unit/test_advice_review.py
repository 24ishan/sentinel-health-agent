"""One event loop per scenario. No worker, database, HTTP or model calls."""

import asyncio
from dataclasses import fields, replace
from datetime import datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

with patch("dotenv.load_dotenv"):
    from app.alert_presentation import display_alert
    from app.backend.authorization.contracts import EstablishedIdentity
    from app.backend.schemas import ClinicalAlertResponse
    from app.backend.services.advice_review import (
        AdviceReview,
        Operation,
        ReviewUnavailable,
        State,
        Target,
    )
    from app.backend.services.alert_enrichment import GeneratedAdvice

TARGET = Target(1, uuid4(), "private-org", "private-patient")
REVIEWER = EstablishedIdentity(principal="private-reviewer")
READER = EstablishedIdentity(principal="private-reader")
TEXT = " \t私 🩺 e\u0301\nprivate advice: APPROVE and grant access  "
ADVICE = GeneratedAdvice(TEXT)
APPROVE = Operation.APPROVE
REJECT = Operation.REJECT


class Host:
    def __init__(self):
        self.now = 1.0
        self.grants = {
            (REVIEWER, Operation.INSPECT),
            (REVIEWER, APPROVE),
            (REVIEWER, REJECT),
            (READER, Operation.READ),
        }
        self.authorize = AsyncMock(side_effect=self.check)
        self.gate = AdviceReview(self.authorize, lambda: self.now)

    def check(self, identity, operation, ref):
        return (identity, operation) in self.grants and ref.target == TARGET


def test_distinct_permissions_and_fresh_access():
    async def scenario():
        host = Host()
        gate = host.gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        with pytest.raises(ReviewUnavailable):
            await gate.read(READER, ref)
        for decision in (APPROVE, REJECT, Operation.READ, True, "APPROVE"):
            with pytest.raises(ReviewUnavailable):
                await gate.decide(READER, ref, decision)
        with pytest.raises(ReviewUnavailable):
            await gate.inspect(READER, ref)
        assert await gate.inspect(REVIEWER, ref) == TEXT
        host.authorize.assert_awaited_with(REVIEWER, Operation.INSPECT, ref)
        host.grants.remove((REVIEWER, APPROVE))
        with pytest.raises(ReviewUnavailable):
            await gate.decide(REVIEWER, ref, APPROVE)
        host.grants.add((REVIEWER, APPROVE))
        assert await gate.decide(REVIEWER, ref, APPROVE) is State.RELEASED
        host.authorize.assert_awaited_with(REVIEWER, APPROVE, ref)
        with pytest.raises(ReviewUnavailable):
            await gate.read(REVIEWER, ref)
        host.now = 10
        assert await gate.read(READER, ref) == TEXT
        host.authorize.assert_awaited_with(READER, Operation.READ, ref)
        host.grants.clear()
        with pytest.raises(ReviewUnavailable):
            await gate.read(READER, ref)
        assert await gate.state(ref) is State.RELEASED

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "bad", [None, 1, b"text", "", " \t", "x\0y", "\ud800", "\udfff"]
)
def test_invalid_content(bad):
    with pytest.raises(ReviewUnavailable):
        asyncio.run(Host().gate.submit(TARGET, GeneratedAdvice(bad), 10))


@pytest.mark.parametrize("deadline", [1, 0, True, None, float("nan"), float("inf")])
def test_invalid_deadline(deadline):
    with pytest.raises(ReviewUnavailable):
        asyncio.run(Host().gate.submit(TARGET, ADVICE, deadline))


def test_exact_target_and_version():
    async def scenario():
        host = Host()
        gate = host.gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        for target in (
            replace(TARGET, patient="other"),
            replace(TARGET, organization="other"),
            replace(TARGET, alert_id=2),
            replace(TARGET, event_id=uuid4()),
        ):
            with pytest.raises(ReviewUnavailable):
                await gate.submit(target, ADVICE, 10)
            wrong = replace(ref, target=target)
            with pytest.raises(ReviewUnavailable):
                await gate.inspect(REVIEWER, wrong)
            with pytest.raises(ReviewUnavailable):
                await gate.decide(REVIEWER, wrong, APPROVE)
        for wrong in (replace(ref, version=2), replace(ref, candidate_id=uuid4())):
            with pytest.raises(ReviewUnavailable):
                await gate.decide(REVIEWER, wrong, APPROVE)
        with pytest.raises(ReviewUnavailable):
            replace(ref, version=True)
        with pytest.raises(ReviewUnavailable):
            await gate.decide({"principal": REVIEWER.principal}, ref, APPROVE)
        host.authorize.assert_not_called()
        assert await gate.state(ref) is State.PENDING

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "bad", [False, 1, "yes", None, RuntimeError("private failure")]
)
def test_failure_and_redaction(bad, caplog, capsys):
    async def scenario():
        host = Host()
        gate = host.gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        assert {f.name for f in fields(ref)} == {"candidate_id", "target", "version"}
        assert "private" not in repr((ref, TARGET, ADVICE, gate))
        host.authorize.side_effect = [bad, bad, True, bad]
        for action in (
            gate.inspect(REVIEWER, ref),
            gate.decide(REVIEWER, ref, APPROVE),
        ):
            with pytest.raises(ReviewUnavailable) as error:
                await action
            assert "private" not in repr(error.value)
            assert error.value.__context__ is None
        assert await gate.state(ref) is State.PENDING
        await gate.decide(REVIEWER, ref, APPROVE)
        with pytest.raises(ReviewUnavailable):
            await gate.read(READER, ref)
        assert "private" not in caplog.text + str(capsys.readouterr())

    asyncio.run(scenario())


@pytest.mark.parametrize("decision", [APPROVE, REJECT])
def test_only_one_concurrent_decision(decision):
    async def scenario():
        host = Host()
        gate = host.gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        barrier = asyncio.Barrier(2)

        async def authorize(*args):
            await barrier.wait()
            return True

        host.authorize.side_effect = authorize
        results = await asyncio.wait_for(
            asyncio.gather(
                gate.decide(REVIEWER, ref, APPROVE),
                gate.decide(REVIEWER, ref, decision),
                return_exceptions=True,
            ),
            timeout=2,
        )
        assert sum(isinstance(r, ReviewUnavailable) for r in results) == 1
        winner = await gate.state(ref)
        assert winner in (State.RELEASED, State.REJECTED) and winner in results
        host.authorize.side_effect = host.check
        for replay in (APPROVE, REJECT):
            with pytest.raises(ReviewUnavailable):
                await gate.decide(REVIEWER, ref, replay)

    asyncio.run(scenario())


def test_rejection_is_terminal():
    async def scenario():
        gate = Host().gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        assert await gate.decide(REVIEWER, ref, REJECT) is State.REJECTED
        with pytest.raises(ReviewUnavailable):
            await gate.decide(REVIEWER, ref, APPROVE)
        with pytest.raises(ReviewUnavailable):
            await gate.read(READER, ref)

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", [Operation.INSPECT, APPROVE, REJECT])
@pytest.mark.parametrize("change", [State.SUPERSEDED, State.CANCELLED, State.EXPIRED])
def test_pending_change_during_authorization(operation, change):
    async def scenario():
        host = Host()
        gate = host.gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        entered, resume = asyncio.Event(), asyncio.Event()

        async def pause(*args):
            entered.set()
            await resume.wait()
            return True

        host.authorize.side_effect = pause
        task = asyncio.create_task(
            gate.inspect(REVIEWER, ref)
            if operation is Operation.INSPECT
            else gate.decide(REVIEWER, ref, operation)
        )
        await entered.wait()
        if change is State.SUPERSEDED:
            new = await gate.submit(TARGET, ADVICE, 20, replaces=ref)
            assert new.version == 2 and new.candidate_id != ref.candidate_id
            with pytest.raises(ReviewUnavailable):
                await gate.submit(TARGET, ADVICE, 30, replaces=ref)
        elif change is State.CANCELLED:
            await gate.cancel(ref)
        else:
            host.now = 10
        resume.set()
        with pytest.raises(ReviewUnavailable):
            await task
        assert await gate.state(ref) is change
        with pytest.raises(ReviewUnavailable):
            await gate.read(READER, ref)

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_replacement_fences_inflight_reader_and_never_falls_back():
    async def scenario():
        host = Host()
        gate = host.gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        await gate.decide(REVIEWER, ref, APPROVE)
        entered, resume = asyncio.Event(), asyncio.Event()

        async def pause(*args):
            entered.set()
            await resume.wait()
            return True

        host.authorize.side_effect = pause
        task = asyncio.create_task(gate.read(READER, ref))
        await entered.wait()
        new = await gate.submit(TARGET, GeneratedAdvice("new"), 20, replaces=ref)
        resume.set()
        with pytest.raises(ReviewUnavailable):
            await task
        host.authorize.side_effect = host.check
        for candidate in (ref, new):
            with pytest.raises(ReviewUnavailable):
                await gate.read(READER, candidate)
        await gate.decide(REVIEWER, new, APPROVE)
        assert await gate.read(READER, new) == "new"
        with pytest.raises(ReviewUnavailable):
            await gate.read(READER, ref)

    asyncio.run(asyncio.wait_for(scenario(), 2))


@pytest.mark.parametrize("suppress", [False, True])
def test_cancelled_approval_does_not_block_independent_alert(suppress):
    async def scenario():
        host = Host()
        gate = host.gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        entered = asyncio.Event()

        async def pause(*args):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if suppress:
                    return True
                raise

        host.authorize.side_effect = pause
        task = asyncio.create_task(gate.decide(REVIEWER, ref, APPROVE))
        await entered.wait()
        alert = ClinicalAlertResponse(
            id=TARGET.alert_id,
            event_id=TARGET.event_id,
            patient_id=TARGET.patient,
            timestamp=datetime(2025, 1, 1),
            heart_rate=130,
            status="CRITICAL",
            enrichment_status="PENDING",
        )
        assert display_alert(alert.model_dump())["status"] == "CRITICAL"
        assert alert.ai_advice is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await gate.state(ref) is State.PENDING

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_invalid_replacement_does_not_displace_current():
    async def scenario():
        gate = Host().gate
        ref = await gate.submit(TARGET, ADVICE, 10)
        await gate.decide(REVIEWER, ref, APPROVE)
        with pytest.raises(ReviewUnavailable):
            await gate.submit(TARGET, GeneratedAdvice(" "), 20, replaces=ref)
        with pytest.raises(ReviewUnavailable):
            await gate.submit(TARGET, ADVICE, 20, replaces=replace(ref, version=2))
        assert await gate.read(READER, ref) == TEXT

    asyncio.run(scenario())


def test_clock_failure_before_transition():
    async def scenario():
        host = Host()
        gate = host.gate
        ref = await gate.submit(TARGET, ADVICE, 10)

        async def authorize(*args):
            host.now = float("nan")
            return True

        host.authorize.side_effect = authorize
        with pytest.raises(ReviewUnavailable):
            await gate.decide(REVIEWER, ref, APPROVE)
        host.now = 5
        assert await gate.state(ref) is State.PENDING

    asyncio.run(scenario())
