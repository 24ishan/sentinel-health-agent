"""Application-owned completed turns. Each run owns its reader and lease."""

import asyncio
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from .contracts import Outcome, Scope, Status, Turn, valid_handle
from .graph import MAX_MESSAGE, MAX_RESULT, Orchestrator
from .policy import StopTurn

HISTORY_CHARS = 8192
HISTORY_PAIRS = 16
LEASE_SECONDS = 75
MAX_TURN_SECONDS = 60


class SessionError(Exception):
    """Closed error vocabulary for lifecycle operations."""

    def __init__(self, status: Status):
        self.status = status
        super().__init__(status.value)


def check_access(scope: Scope, handle: object):
    if not valid_handle(handle) or not scope.permissions:
        raise SessionError(Status.DENIED)


@dataclass(frozen=True)
class Checkpoint:
    handle: str
    completed_generation: int
    history: tuple[str, ...]

    def append(self, message: str, answer: str) -> tuple[str, ...]:
        if not (0 < len(message) <= MAX_MESSAGE and 0 < len(answer) <= MAX_RESULT):
            raise ValueError("Invalid completed turn")
        entries = (*self.history, message, answer)[-2 * HISTORY_PAIRS :]
        while sum(map(len, entries)) > HISTORY_CHARS:
            entries = entries[2:]
        return entries


@dataclass(frozen=True)
class Lease:
    checkpoint: Checkpoint
    generation: int
    token: UUID


class Store(Protocol):
    async def create(self, scope: Scope) -> str: ...
    async def load(self, scope: Scope, handle: str) -> Checkpoint: ...
    async def clear(self, scope: Scope, handle: str) -> None: ...
    async def claim(self, scope: Scope, handle: str) -> Lease: ...
    async def release(self, scope: Scope, lease: Lease) -> None: ...
    async def publish(
        self, scope: Scope, lease: Lease, message: str, answer: str
    ) -> None: ...


class Conversations:
    """Trusted host boundary. Use freshly authorized synthetic scopes per operation."""

    def __init__(self, agent: Orchestrator, store: Store):
        self.agent = agent
        self.store = store

    def _authorize(self, scope: Scope):
        if not scope.permissions or not scope.permissions <= self.agent.enabled:
            raise SessionError(Status.DENIED)

    async def create(self, scope: Scope) -> str:
        self._authorize(scope)
        return await self.store.create(scope)

    async def load(self, scope: Scope, handle: str) -> Checkpoint:
        self._authorize(scope)
        check_access(scope, handle)
        return await self.store.load(scope, handle)

    async def clear(self, scope: Scope, handle: str) -> None:
        self._authorize(scope)
        check_access(scope, handle)
        await self.store.clear(scope, handle)

    async def run(self, request: Turn, scope: Scope) -> Outcome:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(
            self.agent.limits.overall_seconds, MAX_TURN_SECONDS
        )
        lease = None
        publishing = False

        async def read(trusted: Scope, handle: str) -> tuple[str, ...]:
            nonlocal lease
            try:
                lease = await self.store.claim(trusted, handle)
            except SessionError as exc:
                raise StopTurn(exc.status) from None
            return lease.checkpoint.history

        try:
            self._authorize(scope)
            check_access(scope, request.conversation)
        except SessionError:
            return Outcome(Status.DENIED, 0, 0, 0, ())

        try:
            outcome = await self.agent._run(request, scope, read, deadline)
            if outcome.status != Status.SUCCESS:
                return outcome
            if not lease or not outcome.text:
                return replace(outcome, status=Status.DEPENDENCY_FAILURE, text=None)
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if loop.time() >= deadline:
                return replace(outcome, status=Status.BUDGET_EXHAUSTED, text=None)

            # After sending publication, never issue a compensating write.
            publishing = True
            try:
                async with asyncio.timeout_at(deadline):
                    await self.store.publish(
                        scope, lease, request.message, outcome.text
                    )
            except Exception as exc:
                if asyncio.current_task().cancelling():
                    raise asyncio.CancelledError from None
                status = Status.PUBLICATION_UNKNOWN
                if (
                    isinstance(exc, SessionError)
                    and exc.status == Status.OWNERSHIP_LOST
                ):
                    status = exc.status
                return replace(outcome, status=status, text=None)
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            return outcome
        finally:
            if lease is not None and not publishing:
                try:
                    async with asyncio.timeout(2):
                        await self.store.release(scope, lease)
                except Exception:
                    # A failed release cannot change history. Let the fence expire.
                    pass
