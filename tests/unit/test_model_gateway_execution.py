"""Scripted loop-local providers. No client construction."""

import asyncio
from dataclasses import asdict, replace

import pytest

from app.backend.model_gateway.accounting import Outcome
from app.backend.model_gateway.contracts import Model
from app.backend.model_gateway.execution import Gateway, Policy, Route, TransientError


def deadline(seconds=2):
    return asyncio.get_running_loop().time() + seconds


async def echo(payload, observation):
    observation.begin()
    observation.dispatched = True
    observation.effective = Model.LLAMA
    return payload


PRIMARY = Route(Model.LLAMA, echo, "a" * 64)


def test_success_and_expiration():
    async def run():
        gateway = Gateway(PRIMARY)
        payload = {"tool_calls": ["synthetic-private"]}
        success = await gateway.run(payload, deadline=deadline())
        assert success.value is payload
        assert "synthetic-private" not in repr(success)
        record = success.record
        assert record.outcome is Outcome.SUCCESS
        assert record.queue_seconds == 0
        (attempt,) = record.attempts
        assert 0 < attempt.elapsed_seconds <= record.elapsed_seconds
        assert attempt.dispatched and attempt.effective is Model.LLAMA
        assert attempt.cost.amount is None
        expired = await gateway.run(payload, deadline=deadline(-1))
        assert expired.record.request_id != record.request_id
        assert expired.record.outcome is Outcome.TIMEOUT
        assert not expired.record.attempts
        await gateway.aclose()
        assert (
            await gateway.run(payload, deadline=deadline())
        ).record.outcome is Outcome.REJECTED

    asyncio.run(run())


@pytest.mark.parametrize(
    "options",
    [
        {"active": True},
        {"waiting": -1},
        {"primary_attempts": 4},
        {"primary_attempts": 0},
        {"retry_seconds": float("inf")},
        {"wait_seconds": float("nan")},
        {"attempt_seconds": 0},
    ],
)
def test_invalid_policy(options):
    with pytest.raises(ValueError):
        Policy(**options)


@pytest.mark.parametrize("short_deadline", [False, True])
def test_bounded_wait_and_saturation(short_deadline):
    async def run():
        blocked = asyncio.Event()
        entered = asyncio.Event()

        async def hold(payload, obs):
            entered.set()
            await blocked.wait()
            return await echo(payload, obs)

        gateway = Gateway(
            replace(PRIMARY, call=hold),
            Policy(waiting=1, wait_seconds=1 if short_deadline else 0.02),
        )
        active = asyncio.create_task(gateway.run(1, deadline=deadline()))
        await entered.wait()
        queued = asyncio.create_task(
            gateway.run(2, deadline=deadline(0.02 if short_deadline else 2))
        )
        await asyncio.sleep(0)
        rejected = await gateway.run(3, deadline=deadline())
        assert rejected.record.outcome is Outcome.OVERLOADED
        assert rejected.record.attempts == ()
        assert rejected.record.queue_seconds == 0
        waited = (await queued).record
        assert waited.outcome is (
            Outcome.TIMEOUT if short_deadline else Outcome.OVERLOADED
        )
        assert 0 < waited.queue_seconds <= waited.elapsed_seconds
        assert not waited.attempts
        blocked.set()
        assert (await active).value == 1
        await gateway.aclose()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_parallel_slots_queue_cancellation_and_handoff():
    async def run():
        release = asyncio.Event()
        full = asyncio.Event()
        active = 0

        async def hold(payload, obs):
            nonlocal active
            active += 1
            assert active <= 2
            if active == 2:
                full.set()
            await release.wait()
            active -= 1
            return await echo(payload, obs)

        policy = Policy(active=2, waiting=1)
        with pytest.raises(ValueError):
            Gateway(PRIMARY, policy)
        gateway = Gateway(replace(PRIMARY, call=hold, sequential=False), policy)

        def launch(n):
            return asyncio.create_task(gateway.run(n, deadline=deadline()))

        first, second = launch(1), launch(2)
        await full.wait()
        queued = launch(3)
        await asyncio.sleep(0)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError) as error:
            await queued
        assert not error.value.gateway_record.attempts
        last = launch(4)
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(first, second, last)
        assert [r.value for r in results] == [1, 2, 4]
        record = results[-1].record
        assert record.queue_seconds > 0
        assert (
            record.queue_seconds + record.attempts[0].elapsed_seconds
            <= record.elapsed_seconds
        )
        await gateway.aclose()

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("cause", ["attempt", "request", "caller"])
@pytest.mark.parametrize("late_error", [False, True])
def test_suppression_retains_capacity_and_shutdown_drains(cause, late_error):
    async def run():
        started = asyncio.Event()
        suppressed = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def stubborn(payload, obs):
            obs.begin()
            calls.append(obs.deadline)
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                suppressed.set()
                await release.wait()
            if late_error:
                raise RuntimeError("synthetic-sensitive")
            return await echo(payload, obs)

        gateway = Gateway(
            replace(PRIMARY, call=stubborn),
            Policy(
                attempt_seconds=0.02 if cause == "attempt" else 2, primary_attempts=3
            ),
            public_fallback=PRIMARY,
        )
        end = deadline(0.02 if cause == "request" else 2)
        task = asyncio.create_task(gateway.run(1, deadline=end, public=True))
        await started.wait()
        if cause == "caller":
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as error:
                await task
            record = error.value.gateway_record
            assert record.outcome is Outcome.CANCELLED
        else:
            result = await task
            assert result.value is None
            record = result.record
            assert record.outcome is Outcome.TIMEOUT
        assert len(calls) == 1 and calls[0] <= end
        assert len(record.attempts) == 1
        assert record.attempts[0].outcome is record.outcome
        assert record.attempts[0].dispatched is None
        await suppressed.wait()
        blocked = await gateway.run(2, deadline=deadline())
        assert blocked.record.outcome is Outcome.OVERLOADED
        closing = asyncio.create_task(gateway.aclose())
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        await closing
        await gateway.aclose()
        assert record.attempts[0].effective is None

    asyncio.run(asyncio.wait_for(run(), 3))


def test_default_retries_fallback_and_budget():
    async def run():
        calls = []

        async def unavailable(payload, obs):
            calls.append(payload)
            obs.begin()
            raise TransientError("synthetic-private")

        route = replace(PRIMARY, call=unavailable)
        default = Gateway(route)
        result = await default.run("synthetic-private", deadline=deadline())
        assert result.record.outcome is Outcome.FAILURE
        assert "synthetic-private" not in str(asdict(result.record))
        assert len(calls) == 1
        gateway = Gateway(
            route,
            Policy(primary_attempts=2, retry_seconds=0.01),
            public_fallback=PRIMARY,
        )
        private = await gateway.run("restricted", deadline=deadline())
        assert private.record.outcome is Outcome.FAILURE
        assert len(private.record.attempts) == 2
        public = await gateway.run("example", deadline=deadline(), public=True)
        assert public.value == "example"
        assert [a.fallback for a in public.record.attempts] == [False, False, True]
        assert [a.ordinal for a in public.record.attempts] == [1, 2, 3]
        elapsed = sum(a.elapsed_seconds for a in public.record.attempts)
        assert public.record.elapsed_seconds >= elapsed + 0.015
        short = Gateway(route, Policy(primary_attempts=2, retry_seconds=3))
        exhausted = await short.run("x", deadline=deadline())
        assert exhausted.record.outcome is Outcome.TIMEOUT
        assert len(exhausted.record.attempts) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "error", [ValueError, RuntimeError, TimeoutError, asyncio.CancelledError]
)
def test_terminal_failure_no_retry_or_fallback(error):
    async def run():
        async def terminal(payload, obs):
            raise error("synthetic-private")

        gateway = Gateway(
            replace(PRIMARY, call=terminal),
            Policy(primary_attempts=3),
            public_fallback=PRIMARY,
        )
        result = await gateway.run("x", deadline=deadline(), public=True)
        assert len(result.record.attempts) == 1
        assert result.record.attempts[0].dispatched is False
        assert result.record.outcome is {
            TimeoutError: Outcome.TIMEOUT,
            asyncio.CancelledError: Outcome.CANCELLED,
        }.get(error, Outcome.FAILURE)
        assert "synthetic-private" not in repr(result)

    asyncio.run(run())


def test_fallback_compatibility():
    async def run():
        vector = Route(Model.NOMIC, echo, "a" * 64, 768)
        for alternate in (
            PRIMARY,
            replace(vector, digest="b" * 64),
            replace(vector, dimension=512),
        ):
            with pytest.raises(ValueError):
                Gateway(vector, public_fallback=alternate)
        with pytest.raises(ValueError):
            Gateway(replace(PRIMARY, digest=None), public_fallback=PRIMARY)

    asyncio.run(run())


@pytest.mark.parametrize("transient", [False, True])
def test_incompatible_response_never_retried(transient):
    async def mismatch(payload, obs):
        obs.dispatched = True
        obs.effective = Model.NOMIC
        if transient:
            raise TransientError
        return payload

    async def run():
        gateway = Gateway(
            replace(PRIMARY, call=mismatch),
            Policy(primary_attempts=3),
            public_fallback=PRIMARY,
        )
        result = await gateway.run("secret", deadline=deadline(), public=True)
        assert result.record.outcome is Outcome.FAILURE
        assert result.value is None
        (attempt,) = result.record.attempts
        assert attempt.effective is None

    asyncio.run(run())


def test_retry_succeeds_and_releases_capacity():
    async def run():
        calls = 0

        async def provider(payload, obs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TransientError
            return await echo(payload, obs)

        gateway = Gateway(
            replace(PRIMARY, call=provider),
            Policy(primary_attempts=2, retry_seconds=0.001),
        )
        result = await gateway.run(1, deadline=deadline())
        assert result.value == 1
        assert [a.outcome for a in result.record.attempts] == [
            Outcome.FAILURE,
            Outcome.SUCCESS,
        ]
        assert (await gateway.run(2, deadline=deadline())).value == 2
        assert calls == 3

    asyncio.run(run())


def test_expired_result_before_timer_callback(monkeypatch):
    async def run():
        loop = asyncio.get_running_loop()
        real = loop.time
        offset = 0

        async def late(payload, observation):
            nonlocal offset
            observation.dispatched = True
            offset += 5
            return payload

        monkeypatch.setattr(loop, "time", lambda: real() + offset)
        gateway = Gateway(replace(PRIMARY, call=late))
        result = await gateway.run("late", deadline=deadline())
        assert result.value is None
        assert result.record.outcome is Outcome.TIMEOUT

    asyncio.run(run())


def test_cancelled_slot_transfers_to_waiter_only_after_local_exit():
    async def run():
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def provider(payload, obs):
            calls.append(payload)
            if payload == 1:
                started.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    await release.wait()
                    raise ValueError("late")
            return await echo(payload, obs)

        gateway = Gateway(replace(PRIMARY, call=provider), Policy(waiting=1))
        first = asyncio.create_task(gateway.run(1, deadline=deadline()))
        await started.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(gateway.run(2, deadline=deadline()))
        await asyncio.sleep(0)
        assert calls == [1]
        release.set()
        assert (await second).value == 2
        assert calls == [1, 2]
        await gateway.aclose()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_loop_ownership():
    async def construct():
        return Gateway(PRIMARY)

    gateway = asyncio.run(construct())
    with pytest.raises(RuntimeError, match="another event loop"):
        asyncio.run(gateway.aclose())
