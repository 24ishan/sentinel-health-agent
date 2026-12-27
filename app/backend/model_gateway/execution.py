"""One loop-local admission boundary for a trusted, fixed provider route."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Generic, TypeVar
from uuid import uuid4

from .accounting import Attempt, Count, Outcome, Request
from .contracts import Model, Operation

InputT = TypeVar("InputT")
OutputT = TypeVar("OutputT")


class TransientError(Exception):
    """Only explicitly classified, retry-safe failures qualify for another call."""


def _seconds(value: float) -> bool:
    return type(value) in (int, float) and 0 < value < float("inf")


@dataclass(frozen=True, slots=True)
class Policy:
    active: int = 1
    waiting: int = 0
    wait_seconds: float = 1.0
    attempt_seconds: float = 25.0
    primary_attempts: int = 1
    retry_seconds: float = 0.1

    def __post_init__(self):
        if (
            type(self.active) is not int
            or self.active < 1
            or type(self.waiting) is not int
            or self.waiting < 0
            or type(self.primary_attempts) is not int
            or not 1 <= self.primary_attempts <= 3
            or not _seconds(self.wait_seconds)
            or not _seconds(self.attempt_seconds)
            or not _seconds(self.retry_seconds)
        ):
            raise ValueError("Invalid gateway policy")


@dataclass(slots=True)
class Observation:
    """Per-call metadata only. Snapshot it before returning control to the host."""

    deadline: float
    revoked: bool = False
    dispatched: bool | None = False
    effective: Model | None = None
    input_tokens: Count = Count()
    output_tokens: Count = Count()
    provider_seconds: float | None = None

    def check(self):
        if self.revoked or asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        if asyncio.get_running_loop().time() >= self.deadline:
            raise TimeoutError

    def begin(self):
        """SDK entry alone cannot establish that the request was sent."""
        self.check()
        self.dispatched = None

    def snapshot(self, model, ordinal, fallback, outcome, elapsed):
        try:
            alias = {Model.LLAMA_BASE: Model.LLAMA, Model.NOMIC_BASE: Model.NOMIC}.get(
                model
            )
            if (
                self.effective is not None
                and self.effective is not model
                and self.effective is not alias
            ):
                raise ValueError
            if model.operation is Operation.EMBED and (
                type(self.output_tokens) is not Count
                or self.output_tokens.value is not None
            ):
                raise ValueError
            return Attempt(
                ordinal=ordinal,
                fallback=fallback,
                outcome=outcome,
                elapsed_seconds=elapsed,
                dispatched=self.dispatched,
                effective=self.effective,
                input_tokens=self.input_tokens,
                output_tokens=self.output_tokens,
                provider_seconds=self.provider_seconds,
            )
        except ValueError:
            # Invalid adapter metadata must never mask cancellation or escape.
            return Attempt(
                ordinal=ordinal,
                fallback=fallback,
                outcome=Outcome.FAILURE if outcome is Outcome.SUCCESS else outcome,
                elapsed_seconds=elapsed,
                dispatched=None,
            )


@dataclass(frozen=True, slots=True)
class Route(Generic[InputT, OutputT]):
    model: Model
    call: Callable[[InputT, Observation], Awaitable[OutputT]] = field(repr=False)
    digest: str | None = None
    dimension: int | None = None
    sequential: bool = True
    legacy_unpinned: bool = False

    def __post_init__(self):
        if (
            type(self.model) is not Model
            or self.model is Model.DEFAULT
            or not callable(self.call)
            or type(self.sequential) is not bool
            or type(self.legacy_unpinned) is not bool
        ):
            raise ValueError("Invalid gateway route")
        if self.digest is not None and (
            type(self.digest) is not str
            or not re.fullmatch("[0-9a-f]{64}", self.digest)
        ):
            raise ValueError("Invalid model digest")
        if self.model.operation is Operation.EMBED:
            if (
                (self.digest is None) != self.legacy_unpinned
                or type(self.dimension) is not int
                or self.dimension < 1
            ):
                raise ValueError("Embedding identity required")
        elif self.dimension is not None or self.legacy_unpinned:
            raise ValueError("Unexpected embedding dimension")


@dataclass(frozen=True, slots=True)
class Result(Generic[OutputT]):
    record: Request
    value: OutputT | None = field(default=None, repr=False)


class Gateway(Generic[InputT, OutputT]):
    def __init__(
        self,
        primary: Route[InputT, OutputT],
        policy: Policy = Policy(),
        *,
        public_fallback: Route[InputT, OutputT] | None = None,
    ):
        self._loop = asyncio.get_running_loop()
        if public_fallback is not None and (
            primary.digest is None
            or primary.model is not public_fallback.model
            or primary.digest != public_fallback.digest
            or primary.dimension != public_fallback.dimension
        ):
            raise ValueError("Incompatible public fallback")
        if policy.active > 1 and (
            primary.sequential or (public_fallback and public_fallback.sequential)
        ):
            raise ValueError("Sequential route requires one active request")
        self._primary = primary
        self._fallback = public_fallback
        self._policy = policy
        self._slots = asyncio.BoundedSemaphore(policy.active)
        self._waiting = 0
        self._unfinished = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._closed = False
        self._draining: set[asyncio.Task] = set()

    def _check_loop(self):
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("Gateway belongs to another event loop")

    def stop_admission(self):
        self._check_loop()
        self._closed = True

    async def aclose(self):
        """Stop admission and drain accepted requests before client shutdown."""
        self.stop_admission()
        await self._idle.wait()

    def _finish(self, acquired: bool):
        if acquired:
            self._slots.release()
        self._unfinished -= 1
        if not self._unfinished:
            self._idle.set()

    def _drained(self, task: asyncio.Task):
        self._draining.remove(task)
        if not task.cancelled():
            task.exception()
        self._finish(True)

    async def run(
        self, payload: InputT, *, deadline: float, public: bool = False
    ) -> Result[OutputT]:
        self._check_loop()
        if (
            type(deadline) not in (int, float)
            or not -float("inf") < deadline < float("inf")
            or type(public) is not bool
        ):
            raise ValueError("Invalid request policy")
        clock = self._loop.time
        start = clock()
        request_id = uuid4()
        model = self._primary.model
        attempts: list[Attempt] = []
        queue = 0.0
        items = None

        def result(outcome, value=None):
            return Result(
                Request(
                    request_id=request_id,
                    operation=model.operation,
                    requested=model,
                    outcome=outcome,
                    elapsed_seconds=clock() - start,
                    queue_seconds=queue,
                    embedding_items=items,
                    attempts=tuple(attempts),
                ),
                value,
            )

        if start >= deadline:
            return result(Outcome.TIMEOUT)
        if self._closed:
            return result(Outcome.REJECTED)
        if model.operation is Operation.EMBED:
            if type(payload) is not tuple or not payload:
                return result(Outcome.REJECTED)
            items = len(payload)
        waiting = self._slots.locked()
        if waiting and self._waiting >= self._policy.waiting:
            return result(Outcome.OVERLOADED)

        self._unfinished += 1
        self._idle.clear()
        acquired = False
        task = None
        try:
            if waiting:
                self._waiting += 1
                queued_at = clock()
                until = min(deadline, queued_at + self._policy.wait_seconds)
                try:
                    async with asyncio.timeout_at(until):
                        await self._slots.acquire()
                        acquired = True
                except TimeoutError:
                    pass
                finally:
                    self._waiting -= 1
                    queue = clock() - queued_at
                if not acquired or clock() >= until:
                    return result(
                        Outcome.TIMEOUT if clock() >= deadline else Outcome.OVERLOADED
                    )
            else:
                await self._slots.acquire()
                acquired = True

            routes = [self._primary] * self._policy.primary_attempts
            if public and self._fallback:
                routes.append(self._fallback)
            for ordinal, route in enumerate(routes, 1):
                if ordinal > 1:
                    if clock() + self._policy.retry_seconds >= deadline:
                        return result(Outcome.TIMEOUT)
                    await asyncio.sleep(self._policy.retry_seconds)
                began = clock()
                if began >= deadline:
                    return result(Outcome.TIMEOUT)
                until = min(deadline, began + self._policy.attempt_seconds)
                observation = Observation(until)
                task = asyncio.create_task(self._invoke(route, payload, observation))
                outcome = Outcome.CANCELLED
                try:
                    outcome, value, transient = await self._wait(task, until)
                finally:
                    attempt = observation.snapshot(
                        route.model,
                        ordinal,
                        ordinal > self._policy.primary_attempts,
                        outcome,
                        clock() - began,
                    )
                    attempts.append(attempt)
                if not transient or ordinal == len(routes):
                    return result(
                        attempt.outcome,
                        value if attempt.outcome is Outcome.SUCCESS else None,
                    )
        except asyncio.CancelledError as exc:
            exc.gateway_record = result(Outcome.CANCELLED).record
            raise
        finally:
            if task is not None and not task.done():
                # Transfer the slot to the task even if cancellation is swallowed.
                observation.revoked = True
                self._draining.add(task)
                task.add_done_callback(self._drained)
                task.cancel()
            else:
                if task is not None and not task.cancelled():
                    task.exception()
                self._finish(acquired)

    async def _wait(self, task, until):
        # asyncio.wait does not await cancellation of a non-cooperative child.
        done, _ = await asyncio.wait((task,), timeout=until - self._loop.time())
        if not done or self._loop.time() >= until:
            return Outcome.TIMEOUT, None, False
        if task.cancelled():
            return Outcome.CANCELLED, None, False
        try:
            return Outcome.SUCCESS, task.result(), False
        except TransientError:
            return Outcome.FAILURE, None, True
        except TimeoutError:
            return Outcome.TIMEOUT, None, False
        except Exception:
            return Outcome.FAILURE, None, False

    @staticmethod
    async def _invoke(route, payload, observation):
        observation.check()
        try:
            value = await route.call(payload, observation)
        except TransientError:
            if observation.effective is not None:
                raise ValueError("Provider already resolved") from None
            raise
        observation.check()
        if observation.dispatched is not True or value is None:
            raise ValueError("Invalid provider result")
        return value
