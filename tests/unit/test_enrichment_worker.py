"""Offline orchestration tests with controlled readiness, delays and shutdown."""

import asyncio
import logging
import signal
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch
from uuid import uuid4

import pytest

with patch("dotenv.load_dotenv"):
    from app.backend import enrichment_worker as entry
    from app.backend.services.alert_enrichment import (
        GeneratedAdvice,
        PermanentFailure,
        RetryableFailure,
    )
    from app.backend.services.enrichment_store import (
        ClaimedJob,
        ErrorCode,
        Finalization,
        StoreFailure,
    )
    from app.backend.services.enrichment_worker import EnrichmentWorker, WorkerSettings

NOW = datetime.now(timezone.utc)
JOB = ClaimedJob(
    1,
    uuid4(),
    NOW,
    "private patient",
    110,
    "WARNING",
    3,
    uuid4(),
    NOW + timedelta(minutes=3),
)
ADVICE = "private advice"
DB_FAILURE = StoreFailure.DB_FAILURE


def run(scenario):
    async def bounded():
        async with asyncio.timeout(3):
            await scenario()

    asyncio.run(bounded())


@pytest.fixture
def store():
    return SimpleNamespace(
        claim=AsyncMock(return_value=JOB),
        complete=AsyncMock(return_value=Finalization.COMPLETED),
        retry=AsyncMock(return_value=Finalization.RETRY_PENDING),
        fail=AsyncMock(return_value=Finalization.FAILED),
        terminalize_exhausted=AsyncMock(return_value=0),
    )


@pytest.fixture
def generator():
    return SimpleNamespace(generate=AsyncMock(return_value=GeneratedAdvice(ADVICE)))


def worker(store, generator, *, wait=None, **settings):
    return EnrichmentWorker(
        store,
        generator,
        WorkerSettings(**{"concurrency": 1, **settings}),
        uniform=lambda low, high: high,
        **({"wait": wait} if wait else {}),
    )


def writes(store):
    return sum(op.await_count for op in (store.complete, store.retry, store.fail))


@pytest.mark.parametrize(
    "setting,value",
    [
        ("concurrency", 0),
        ("concurrency", True),
        ("max_attempts", 1.5),
        ("generation_timeout", 180),
        ("lease_seconds", 120),
        ("retry_base", 301),
        ("retry_cap", float("inf")),
        ("idle_interval", float("nan")),
        ("maintenance_interval", 0),
        ("maintenance_limit", -1),
        ("drain_timeout", 0),
        ("database_timeout", 45),
        ("initialization_timeout", -1),
    ],
)
def test_invalid_settings(setting, value):
    with pytest.raises(ValueError):
        WorkerSettings(**{setting: value})


def test_retry_jitter_and_saturation(store, generator):
    settings = WorkerSettings()
    for pick, factor in [(min, 0.8), (max, 1.0)]:
        service = EnrichmentWorker(store, generator, settings, uniform=pick)
        for attempt, seconds in [(1, 15), (3, 60), (5, 240), (6, 300), (2**31, 300)]:
            assert service.retry_delay(attempt) == timedelta(seconds=factor * seconds)


@pytest.mark.parametrize(
    "outcome,method,args,result",
    [
        (GeneratedAdvice(ADVICE), "complete", (ADVICE,), Finalization.COMPLETED),
        (
            RetryableFailure(ErrorCode.RETRIEVAL_FAILED),
            "retry",
            (ErrorCode.RETRIEVAL_FAILED, timedelta(seconds=60)),
            Finalization.RETRY_PENDING,
        ),
        (
            PermanentFailure(ErrorCode.PATIENT_MISSING),
            "fail",
            (ErrorCode.PATIENT_MISSING,),
            Finalization.FAILED,
        ),
        (GeneratedAdvice(ADVICE), "complete", (ADVICE,), Finalization.OWNERSHIP_LOST),
        (GeneratedAdvice(ADVICE), "complete", (ADVICE,), DB_FAILURE),
    ],
)
def test_routing(store, generator, outcome, method, args, result, caplog):
    caplog.set_level(logging.INFO)
    generator.generate.return_value = outcome

    async def scenario():
        stop = asyncio.Event()

        async def finalize(*args):
            stop.set()
            return result

        getattr(store, method).side_effect = finalize
        await worker(store, generator).run(stop, AsyncMock())

    run(scenario)
    store.claim.assert_awaited_once()
    generator.generate.assert_awaited_once_with(JOB)
    getattr(store, method).assert_awaited_once_with(JOB, *args)
    assert writes(store) == 1
    assert "private" not in caplog.text and str(JOB.lease_token) not in caplog.text
    assert ("uncertain" if result is DB_FAILURE else result.name) in caplog.text


def test_generation_deadline_and_last_attempt(store, generator):
    job = replace(JOB, attempts=5)
    store.claim.return_value = job

    async def scenario():
        stop = asyncio.Event()

        async def hang(job):
            await asyncio.Event().wait()

        async def retry(*args):
            stop.set()
            return Finalization.FAILED

        generator.generate.side_effect = hang
        store.retry.side_effect = retry
        await worker(store, generator, generation_timeout=0.005).run(stop, AsyncMock())

    run(scenario)
    store.retry.assert_awaited_once_with(job, ErrorCode.TIMEOUT, timedelta(seconds=240))
    assert writes(store) == 1


def test_idle_and_uncertain_claim_cooldown(store, generator):
    delays = []
    store.claim.side_effect = [None, *([DB_FAILURE] * 6), None, DB_FAILURE]

    async def wait(stop, delay):
        delays.append(delay)
        if len(delays) == 9:
            stop.set()

    async def scenario():
        await worker(store, generator, wait=wait)._slot(asyncio.Event())

    run(scenario)
    assert delays == [1.1, 1, 2, 4, 8, 10, 10, 1.1, 1]
    generator.generate.assert_not_awaited()
    assert writes(store) == 0


@pytest.mark.parametrize("operation", ["claim", "complete"])
def test_database_deadline_is_uncertain(store, generator, operation):
    async def hang(*args):
        await asyncio.Event().wait()

    async def wait(stop, delay):
        assert delay == 1
        stop.set()

    async def scenario():
        getattr(store, operation).side_effect = hang
        service = worker(store, generator, database_timeout=0.005, wait=wait)
        await service._slot(asyncio.Event())

    run(scenario)
    store.claim.assert_awaited_once()
    assert (
        generator.generate.await_count == writes(store) == int(operation == "complete")
    )


def test_capacity_and_independent_serial_maintenance(store, generator):
    async def scenario():
        stop = asyncio.Event()
        full = asyncio.Event()
        release = asyncio.Event()
        ticks = asyncio.Queue()
        swept = asyncio.Queue()
        active = 0
        peak = 0

        async def generate(job):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 2:
                full.set()
            try:
                await release.wait()
                return GeneratedAdvice(ADVICE)
            finally:
                active -= 1

        async def sweep(*, limit):
            assert limit == 7
            await full.wait()
            swept.put_nowait(True)
            return 7

        async def wait(event, seconds):
            assert seconds == 10
            await ticks.get()

        async def finish(*args):
            if store.complete.await_count == 8:
                stop.set()
                ticks.put_nowait(True)
            return Finalization.COMPLETED

        generator.generate.side_effect = generate
        store.complete.side_effect = finish
        store.terminalize_exhausted.side_effect = sweep
        service = worker(
            store, generator, concurrency=2, maintenance_limit=7, wait=wait
        )
        task = asyncio.create_task(service.run(stop, AsyncMock()))
        for index in range(3):
            if index:
                ticks.put_nowait(True)
            await swept.get()
            assert store.terminalize_exhausted.await_count == index + 1
            assert store.claim.await_count == generator.generate.await_count == 2
        release.set()
        await task
        assert peak == 2
        assert store.claim.await_count == writes(store) == 8

    run(scenario)


def test_initialization_retries_before_claim(store, generator):
    delays = []

    async def wait(stop, seconds):
        assert store.claim.await_count == store.terminalize_exhausted.await_count == 0
        delays.append(seconds)

    async def scenario():
        stop = asyncio.Event()
        ready = AsyncMock(side_effect=[ConnectionError(), TimeoutError(), None])

        async def claim():
            assert ready.await_count == 3
            stop.set()
            return JOB

        store.claim.side_effect = claim
        await worker(store, generator, wait=wait).run(stop, ready)

    run(scenario)
    assert delays == [1, 2]
    generator.generate.assert_not_awaited()


@pytest.mark.parametrize("stage", ["startup", "idle", "claim", "generate", "finalize"])
def test_stop_and_drain(store, generator, stage):
    async def scenario():
        stop = asyncio.Event()
        entered = asyncio.Event()
        release = asyncio.Event()
        ready = AsyncMock()

        async def block(*args):
            entered.set()
            await release.wait()
            return {
                "claim": JOB,
                "generate": GeneratedAdvice(ADVICE),
                "finalize": Finalization.COMPLETED,
            }.get(stage)

        async def idle():
            entered.set()
            return None

        if stage == "idle":
            store.claim.side_effect = idle
        else:
            operations = {
                "startup": ready,
                "claim": store.claim,
                "generate": generator.generate,
                "finalize": store.complete,
            }
            operations[stage].side_effect = block
        service = worker(store, generator, idle_interval=300)
        task = asyncio.create_task(service.run(stop, ready))
        await entered.wait()
        stop.set()
        if stage != "startup":
            release.set()
        await task

    run(scenario)
    assert store.claim.await_count == int(stage != "startup")
    assert (
        generator.generate.await_count
        == writes(store)
        == int(stage in ("generate", "finalize"))
    )


@pytest.mark.parametrize("stage", ["claim", "generate", "finalize"])
def test_forced_drain_and_lease_recovery(store, generator, stage):
    async def scenario():
        stop = asyncio.Event()
        cleaned = asyncio.Event()

        async def block(*args):
            stop.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        operations = {
            "claim": store.claim,
            "generate": generator.generate,
            "finalize": store.complete,
        }
        operations[stage].side_effect = block
        await worker(store, generator, drain_timeout=0.005).run(stop, AsyncMock())
        assert cleaned.is_set()

    run(scenario)
    assert writes(store) == int(stage == "finalize")
    assert generator.generate.await_count == int(stage != "claim")


@pytest.mark.parametrize("mode", ["stop", "cancel", "bug", "rag_close_failure"])
def test_process_resource_ownership(store, generator, mode, caplog):
    events = []
    sessions = Mock()
    engine = SimpleNamespace(dispose=AsyncMock())
    rag = SimpleNamespace(initialize=AsyncMock(), close=AsyncMock())
    database_factory = Mock(return_value=(sessions, engine))
    rag_factory = Mock(return_value=rag)
    caplog.set_level(logging.INFO)

    async def scenario():
        stop = asyncio.Event()
        active = asyncio.Event()

        async def generate(job):
            active.set()
            try:
                if mode == "cancel":
                    await asyncio.Event().wait()
                if mode == "bug":
                    raise TypeError("private exception")
                stop.set()
                return GeneratedAdvice(ADVICE)
            finally:
                await asyncio.sleep(0)
                events.append("generation ended")

        async def close():
            events.append("RAG closed")
            if mode == "rag_close_failure":
                raise RuntimeError("private close failure")

        async def dispose():
            events.append("database disposed")

        generator.generate.side_effect = generate
        rag.close.side_effect = close
        engine.dispose.side_effect = dispose
        with (
            patch.object(entry, "EnrichmentStore", return_value=store) as build_store,
            patch.object(
                entry, "AlertEnrichment", return_value=generator
            ) as build_generator,
        ):
            task = asyncio.create_task(
                entry.run_worker(
                    stop,
                    WorkerSettings(concurrency=1),
                    database_factory=database_factory,
                    rag_factory=rag_factory,
                )
            )
            await active.wait()
            if mode == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif mode in ("bug", "rag_close_failure"):
                with pytest.raises(entry.WorkerError) as error:
                    await task
                assert "private" not in str(error.value)
                assert "failed" in caplog.text
            else:
                await task
            build_store.assert_called_once_with(
                sessions, max_attempts=5, lease_duration=timedelta(seconds=180)
            )
            build_generator.assert_called_once_with(sessions, rag)

    run(scenario)
    assert "private" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert events == ["generation ended", "RAG closed", "database disposed"]
    database_factory.assert_called_once_with()
    rag_factory.assert_called_once_with()
    rag.initialize.assert_awaited_once()
    rag.close.assert_awaited_once()
    engine.dispose.assert_awaited_once()
    assert writes(store) == int(mode in ("stop", "rag_close_failure"))


def test_failed_resource_construction_disposes_database():
    engine = SimpleNamespace(dispose=AsyncMock())

    async def scenario():
        with pytest.raises(entry.WorkerError):
            await entry.run_worker(
                asyncio.Event(),
                WorkerSettings(),
                database_factory=lambda: (Mock(), engine),
                rag_factory=Mock(side_effect=ValueError("private configuration")),
            )

    run(scenario)
    engine.dispose.assert_awaited_once()


def test_signal_handlers_are_scoped_to_process():
    async def scenario():
        loop = asyncio.get_running_loop()

        async def check(stop, settings):
            assert not stop.is_set()
            add.assert_has_calls(
                [call(signal.SIGINT, stop.set), call(signal.SIGTERM, stop.set)]
            )
            add.call_args_list[1].args[1]()
            assert stop.is_set()

        with (
            patch.object(loop, "add_signal_handler") as add,
            patch.object(loop, "remove_signal_handler") as remove,
            patch.object(entry, "run_worker", side_effect=check),
        ):
            await entry._serve(WorkerSettings())
        remove.assert_has_calls([call(signal.SIGINT), call(signal.SIGTERM)])

    run(scenario)


def test_database_configuration_independent_of_kafka():
    import runpy

    required = (
        "POSTGRES_HOST",
        "POSTGRES_USER_NAME",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "POSTGRES_CLINICAL_ALERTS_TABLE",
        "VECTOR_TABLE_NAME",
        "OLLAMA_HOST",
        "MEDICAL_EMBEDDING_MODEL",
        "LLM_MODEL",
    )
    settings = dict.fromkeys(required, "synthetic")
    with patch("os.getenv", side_effect=settings.get):
        config = runpy.run_module("app.utils.config")
        assert config["POSTGRES_DB"] == "synthetic"
        for name in ("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_CONSUMER_TOPIC"):
            with pytest.raises(ValueError):
                config["__getattr__"](name)
            settings[name] = "offline"
            assert config["__getattr__"](name) == "offline"


def test_startup_timeout_and_wrapped_connection_error(store, generator):
    delays = []

    async def wait(stop, seconds):
        delays.append(seconds)

    async def scenario():
        stop = asyncio.Event()

        async def initialize():
            if ready.await_count == 1:
                await asyncio.Event().wait()
            if ready.await_count == 2:
                raise RuntimeError("initialization failed") from ConnectionError()
            stop.set()

        ready = AsyncMock(side_effect=initialize)
        service = worker(store, generator, wait=wait, initialization_timeout=0.005)
        await service.run(stop, ready)
        assert ready.await_count == 3

    run(scenario)
    assert delays == [1, 2]
    store.claim.assert_not_awaited()
    store.terminalize_exhausted.assert_not_awaited()


def test_maintenance_recovers_from_database_failure(store, generator):
    delays = []
    store.terminalize_exhausted.side_effect = [DB_FAILURE, 2]

    async def wait(stop, delay):
        delays.append(delay)
        if len(delays) == 2:
            stop.set()

    async def scenario():
        await worker(store, generator, wait=wait)._maintain(asyncio.Event())

    run(scenario)
    assert delays == [10, 10]
    assert store.terminalize_exhausted.await_args_list == [call(limit=100)] * 2


def test_wrapped_startup_bug_aborts_and_cleans_up(store, generator):
    async def initialize():
        raise RuntimeError("private error") from TypeError("private detail")

    rag = SimpleNamespace(
        initialize=AsyncMock(side_effect=initialize), close=AsyncMock()
    )
    engine = SimpleNamespace(dispose=AsyncMock())

    async def scenario():
        with (
            patch.object(entry, "EnrichmentStore", return_value=store),
            patch.object(entry, "AlertEnrichment", return_value=generator),
            pytest.raises(entry.WorkerError),
        ):
            await entry.run_worker(
                asyncio.Event(),
                WorkerSettings(),
                database_factory=lambda: (Mock(), engine),
                rag_factory=lambda: rag,
            )

    run(scenario)
    store.claim.assert_not_awaited()
    rag.initialize.assert_awaited_once()
    rag.close.assert_awaited_once()
    engine.dispose.assert_awaited_once()
