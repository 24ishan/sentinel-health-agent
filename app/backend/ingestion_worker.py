"""Opt-in durable ingestion process: python -m app.backend.ingestion_worker.

Initialize and verify the group's offsets separately before first startup.
"""

import argparse
import asyncio
import signal
from contextlib import ExitStack

from app import setup_logging
from app.backend.services.kafka_delivery import KafkaDeliveryCoordinator

logger = setup_logging()


class IngestionError(RuntimeError):
    """A sanitized failure for the process supervisor."""


async def _supervise(
    coordinator: KafkaDeliveryCoordinator, stop: asyncio.Event
) -> None:
    if stop.is_set():
        return

    running = asyncio.create_task(coordinator.run())
    requested = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait((running, requested), return_when=asyncio.FIRST_COMPLETED)
    finally:
        requested.cancel()
        unexpected = running.done()
        try:
            # Also request a real drain on external supervisor cancellation.
            drained = not unexpected and await coordinator.stop()
        except (Exception, asyncio.CancelledError):
            # A broken or interrupted stop cannot guarantee that run will wake.
            # Abort only on this failure path, and still join and observe it.
            running.cancel()
            raise
        finally:
            await asyncio.gather(requested, running, return_exceptions=True)

    if running.cancelled() or running.exception() is not None:
        raise IngestionError("Coordinator execution failed")
    if unexpected:
        raise IngestionError("Coordinator exited unexpectedly")
    if not drained:
        raise IngestionError("Coordinator drain failed")


async def run_worker(stop: asyncio.Event) -> None:
    """Own one coordinator and one process-local database pool."""
    if stop.is_set():
        return
    stage = "configuration"
    try:
        from app.utils.config import KAFKA_BOOTSTRAP_SERVERS, KAFKA_CONSUMER_TOPIC

        if not KAFKA_BOOTSTRAP_SERVERS.strip():
            raise IngestionError("Explicit Kafka bootstrap servers required")

        from app.backend.database import (
            AsyncSessionLocal,
            engine,
            validate_database_url,
        )

        coordinator = None
        try:
            validate_database_url()
            stage = "coordinator construction"
            coordinator = KafkaDeliveryCoordinator(
                AsyncSessionLocal,
                bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
                topic=KAFKA_CONSUMER_TOPIC,
            )
            stage = "delivery or drain"
            await _supervise(coordinator, stop)
        finally:
            idle = coordinator is None or coordinator.is_quiescent
            if idle:
                try:
                    async with asyncio.timeout(15):
                        await engine.dispose()
                except Exception:
                    stage = "database disposal"
                    raise
            else:
                # Leave the pool to process teardown. A handler may still be
                # finishing a transaction after run() exhausted its deadline.
                logger.error("Ingestion cleanup incomplete, skipping pool disposal")
        if not idle:
            raise IngestionError("Ingestion cleanup incomplete")
    except Exception:
        logger.error("Ingestion failed during %s", stage)
        raise IngestionError("Ingestion worker failed") from None


async def _serve() -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    with ExitStack() as signals:
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, stop.set)
            except NotImplementedError:
                continue
            signals.callback(loop.remove_signal_handler, signum)
        await run_worker(stop)


def main(argv=None) -> int:
    argparse.ArgumentParser(description="Run durable alert ingestion").parse_args(argv)
    try:
        asyncio.run(_serve())
    except IngestionError:
        return 1
    except KeyboardInterrupt:
        return 130
    except (Exception, asyncio.CancelledError):
        logger.error("Durable ingestion terminated unsuccessfully")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
