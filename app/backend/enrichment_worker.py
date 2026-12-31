"""Opt-in process entry point: python -m app.backend.enrichment_worker."""

import argparse
import asyncio
import signal
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import fields
from datetime import timedelta

from app import setup_logging
from app.backend.services.alert_enrichment import AlertEnrichment
from app.backend.services.enrichment_store import EnrichmentStore
from app.backend.services.enrichment_worker import EnrichmentWorker, WorkerSettings

logger = setup_logging()


class WorkerError(RuntimeError):
    """Sanitized failure surfaced to the process supervisor."""


def _database():
    # The standalone process owns this module's one engine. FastAPI has its own
    # process and keeps its existing Kafka validation.
    from app.backend.database import AsyncSessionLocal, engine

    return AsyncSessionLocal, engine


def _rag():
    from app.utils.config import validate_enrichment_settings

    validate_enrichment_settings()
    from app.backend.services.rag_service import MedicalRAG

    return MedicalRAG()


async def _close(callback: Callable[[], Awaitable[None]], timeout: float) -> None:
    async with asyncio.timeout(timeout):
        await callback()


async def run_worker(
    stop: asyncio.Event,
    settings: WorkerSettings,
    *,
    database_factory=_database,
    rag_factory=_rag,
    trace_attempts: bool = False,
    trace_details: bool = False,
) -> None:
    """Own one set of resources, even across repeated initialization attempts."""
    logger.info("Starting enrichment worker")
    try:
        async with AsyncExitStack() as resources:
            sessions, engine = database_factory()
            resources.push_async_callback(
                _close, engine.dispose, settings.database_timeout
            )
            store = EnrichmentStore(
                sessions,
                max_attempts=settings.max_attempts,
                lease_duration=timedelta(seconds=settings.lease_seconds),
            )
            if trace_attempts or trace_details:
                async with asyncio.timeout(settings.database_timeout):
                    await store.enable_tracing(details=trace_details)
            rag = rag_factory()
            resources.push_async_callback(_close, rag.close, settings.database_timeout)
            worker = EnrichmentWorker(store, AlertEnrichment(sessions, rag), settings)
            await worker.run(stop, rag.initialize)
    except Exception:
        # Never log exception strings, task groups, SQL parameters or tracebacks.
        logger.error("Enrichment worker or resource cleanup failed")
        raise WorkerError("Enrichment worker failed") from None
    finally:
        logger.info("Enrichment worker stopped")


async def _serve(
    settings: WorkerSettings, *, trace_attempts=False, trace_details=False
) -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    installed = []
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, stop.set)
            except NotImplementedError:
                continue
            installed.append(signum)
        if trace_attempts or trace_details:
            await run_worker(
                stop, settings, trace_attempts=True, trace_details=trace_details
            )
        else:
            await run_worker(stop, settings)
    finally:
        for signum in installed:
            loop.remove_signal_handler(signum)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run durable alert enrichment", allow_abbrev=False
    )
    parser.add_argument("--trace-attempts", action="store_true", help="Requires 007")
    parser.add_argument(
        "--trace-details", action="store_true", help="Include 007 and 008"
    )
    for setting in fields(WorkerSettings):
        parser.add_argument(
            "--" + setting.name.replace("_", "-"),
            type=setting.type,
            default=setting.default,
            help=f"Default: {setting.default}"
            + (" seconds" if setting.type is float else ""),
        )
    try:
        args = vars(parser.parse_args())
        trace = args.pop("trace_attempts")
        details = args.pop("trace_details")
        settings = WorkerSettings(**args)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        asyncio.run(_serve(settings, trace_attempts=trace, trace_details=details))
    except WorkerError:
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
