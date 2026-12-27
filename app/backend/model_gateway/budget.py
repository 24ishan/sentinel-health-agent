"""Carry caller deadlines across async LangChain and LangGraph boundaries."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar

_budget = ContextVar[asyncio.Timeout | None]("model_budget", default=None)


def model_deadline(seconds: float) -> float:
    limit = asyncio.get_running_loop().time() + seconds
    caller = _budget.get()
    return limit if caller is None else min(limit, caller.when())


def budget_expired() -> bool:
    caller = _budget.get()
    return caller is not None and caller.expired()


@asynccontextmanager
async def model_budget(seconds: float):
    async with asyncio.timeout(seconds) as scope:
        caller = _budget.get()
        earliest = caller if caller and caller.when() <= scope.when() else scope
        token = _budget.set(earliest)
        try:
            yield
        finally:
            _budget.reset(token)


class ModelUnavailable(ValueError):
    """Operational outage without adding a legacy decorator retry."""
