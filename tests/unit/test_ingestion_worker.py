"""Offline entry point tests. No broker, database, OS signals or AI clients."""

import asyncio
import signal
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

with patch("dotenv.load_dotenv"):
    from app.backend import ingestion_worker as worker


@pytest.fixture
def process(monkeypatch):
    events = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def run():
        events.append("run")
        started.set()
        try:
            await release.wait()
        finally:
            events.append("joined")

    async def drain():
        events.append("stop")
        release.set()
        return True

    coordinator = SimpleNamespace(
        run=AsyncMock(side_effect=run),
        stop=AsyncMock(side_effect=drain),
        is_quiescent=True,
    )
    create = Mock(return_value=coordinator)
    monkeypatch.setattr(worker, "KafkaDeliveryCoordinator", create)
    config = SimpleNamespace(
        KAFKA_BOOTSTRAP_SERVERS="offline.invalid:9092", KAFKA_CONSUMER_TOPIC="synthetic"
    )
    database = SimpleNamespace(
        AsyncSessionLocal=object(),
        engine=SimpleNamespace(
            dispose=AsyncMock(side_effect=lambda: events.append("dispose"))
        ),
        validate_database_url=Mock(),
    )
    monkeypatch.setitem(sys.modules, "app.utils.config", config)
    monkeypatch.setitem(sys.modules, "app.backend.database", database)
    return SimpleNamespace(
        coordinator=coordinator,
        create=create,
        db=database,
        started=started,
        release=release,
        events=events,
    )


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_signal_drains_and_removes_handlers(process, signum):
    async def scenario():
        loop = asyncio.get_running_loop()
        handlers = {}
        with (
            patch.object(loop, "add_signal_handler", side_effect=handlers.__setitem__),
            patch.object(loop, "remove_signal_handler", side_effect=handlers.pop),
        ):
            task = asyncio.create_task(worker._serve())
            await process.started.wait()
            assert set(handlers) == {signal.SIGINT, signal.SIGTERM}
            handlers[signum]()
            await task
            assert not handlers

    asyncio.run(asyncio.wait_for(scenario(), 2))
    process.create.assert_called_once_with(
        process.db.AsyncSessionLocal,
        bootstrap_servers="offline.invalid:9092",
        topic="synthetic",
    )
    process.db.validate_database_url.assert_called_once_with()
    assert process.events == ["run", "stop", "joined", "dispose"]


def test_immediate_stop_before_and_during_startup(process):
    stop = asyncio.Event()
    stop.set()
    asyncio.run(worker.run_worker(stop))
    process.create.assert_not_called()
    stop.clear()
    process.db.validate_database_url.side_effect = stop.set
    asyncio.run(worker.run_worker(stop))
    process.coordinator.run.assert_not_awaited()
    assert process.events == ["dispose"]


@pytest.mark.parametrize(
    "failure", [None, RuntimeError("private"), asyncio.CancelledError()]
)
def test_unexpected_exit_needs_no_signal(process, failure, caplog):
    process.coordinator.run.side_effect = failure
    with pytest.raises(worker.IngestionError):
        asyncio.run(asyncio.wait_for(worker.run_worker(asyncio.Event()), 1))
    process.db.engine.dispose.assert_awaited_once()
    assert "private" not in caplog.text


@pytest.mark.parametrize("idle", [True, False])
def test_failed_drain_never_reports_success(process, idle, caplog):
    async def failed_stop():
        process.release.set()
        return False

    process.coordinator.stop.side_effect = failed_stop
    process.coordinator.is_quiescent = idle

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run_worker(stop))
        await process.started.wait()
        stop.set()
        with pytest.raises(worker.IngestionError):
            await task

    asyncio.run(asyncio.wait_for(scenario(), 2))
    assert process.events == ["run", "joined"] + (["dispose"] if idle else [])
    if not idle:
        assert "cleanup incomplete" in caplog.text


@pytest.mark.parametrize("stage", ["validation", "construction", "stop", "dispose"])
def test_fatal_failure_is_sanitized(process, stage, caplog):
    error = RuntimeError("private")
    if stage == "validation":
        process.db.validate_database_url.side_effect = error
    elif stage == "construction":
        process.create.side_effect = error
    elif stage == "stop":
        process.coordinator.stop.side_effect = error
    else:
        process.db.engine.dispose.side_effect = error

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run_worker(stop))
        if stage in ("stop", "dispose"):
            await process.started.wait()
            stop.set()
        with pytest.raises(worker.IngestionError) as exc:
            await task
        assert "private" not in str(exc.value) + caplog.text

    asyncio.run(asyncio.wait_for(scenario(), 2))
    process.db.engine.dispose.assert_awaited_once()
    if stage in ("stop", "dispose"):
        assert "joined" in process.events


def test_supervisor_cancellation_drains_and_propagates(process):
    async def scenario():
        task = asyncio.create_task(worker.run_worker(asyncio.Event()))
        await process.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(scenario(), 2))
    assert process.events == ["run", "stop", "joined", "dispose"]


@pytest.mark.parametrize(
    "failure, expected",
    [(None, 0), (worker.IngestionError(), 1), (KeyboardInterrupt(), 130)],
)
def test_main_exit_status(failure, expected):
    with patch.object(worker, "_serve", AsyncMock(side_effect=failure)):
        assert worker.main([]) == expected


def test_cancellation_during_stop_aborts_and_joins(process):
    async def scenario():
        draining = asyncio.Event()

        async def stop_in_progress():
            draining.set()
            await asyncio.Event().wait()

        process.coordinator.stop.side_effect = stop_in_progress
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run_worker(stop))
        await process.started.wait()
        stop.set()
        await draining.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(scenario(), 2))
    assert process.events == ["run", "joined", "dispose"]


def test_startup_failure_removes_signals(process):
    process.create.side_effect = RuntimeError("private")

    async def scenario():
        loop = asyncio.get_running_loop()
        handlers = {}
        with (
            patch.object(loop, "add_signal_handler", side_effect=handlers.__setitem__),
            patch.object(loop, "remove_signal_handler", side_effect=handlers.pop),
            pytest.raises(worker.IngestionError),
        ):
            await worker._serve()
        assert not handlers

    asyncio.run(scenario())
