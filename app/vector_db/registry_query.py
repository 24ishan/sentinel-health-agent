"""Sequential raw-text queries with a dedicated, already initialized provider."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from math import isfinite
from typing import TypeVar

from app.vector_db.registry_hybrid import HybridHit, RegistryHybridRetrieval
from app.vector_db.registry_ingestion import (
    EmbeddingIdentity,
    OrderedEmbeddingProvider,
    ProviderError,
)
from app.vector_db.registry_retrieval import (
    RegistryRetrieval,
    RetrievedChunk,
    _validate_identity,
    _validate_query,
)
from app.vector_db.registry_staging import _float32

_Result = TypeVar("_Result")


def _checkpoint(deadline: float) -> None:
    if asyncio.current_task().cancelling():
        raise asyncio.CancelledError
    if asyncio.get_running_loop().time() >= deadline:
        raise TimeoutError


def _single_vector(response: Sequence[Sequence[float]]) -> tuple[float, ...]:
    if not isinstance(response, Sequence) or len(response) != 1:
        raise ProviderError("Expected exactly one query embedding")
    vector = response[0]
    if not isinstance(vector, Sequence) or isinstance(vector, (str, bytes, bytearray)):
        raise ProviderError("Expected a numeric query vector")
    try:
        return _float32(vector)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ProviderError("Invalid query embedding") from exc


class _TextQuery:
    def __init__(
        self,
        provider: OrderedEmbeddingProvider,
        expected: EmbeddingIdentity,
        request_timeout: float,
    ) -> None:
        _validate_identity(expected)
        if (
            type(request_timeout) not in (int, float)
            or not isfinite(request_timeout)
            or request_timeout <= 0
        ):
            raise ValueError("Expected a finite positive timeout in seconds")
        self._provider = provider
        self._expected = expected
        self._timeout = request_timeout

    def _check_provider(self) -> None:
        actual = getattr(self._provider, "identity", None)
        try:
            _validate_identity(actual)
        except (TypeError, ValueError) as exc:
            raise ProviderError("Missing or malformed embedding identity") from exc
        if actual != self._expected:
            raise ProviderError("Unexpected embedding identity")

    async def _search(
        self,
        query: str,
        limit: int,
        retrieve: Callable[[tuple[float, ...]], Awaitable[_Result]],
    ) -> _Result:
        _validate_query(query, limit)

        deadline = asyncio.get_running_loop().time() + self._timeout
        async with asyncio.timeout_at(deadline):
            # A dependency may swallow cancellation or translate it to another
            # error. Restore pending cancellation so timeout_at can distinguish
            # its own timeout from an additional caller cancellation.
            try:
                _checkpoint(deadline)
                self._check_provider()
                _checkpoint(deadline)
                response = await self._provider.embed((query,))
                _checkpoint(deadline)
                self._check_provider()
                vector = _single_vector(response)
                _checkpoint(deadline)
                results = await retrieve(vector)
            except asyncio.CancelledError:
                if not asyncio.current_task().cancelling():
                    _checkpoint(deadline)
                raise
            except Exception:
                _checkpoint(deadline)
                raise
            _checkpoint(deadline)
            return results


class RegistryQuery(_TextQuery):
    """Use one provider per sequential caller. The caller owns its lifecycle."""

    def __init__(
        self,
        provider: OrderedEmbeddingProvider,
        reader: RegistryRetrieval,
        expected: EmbeddingIdentity,
        *,
        request_timeout: float = 60,
    ) -> None:
        super().__init__(provider, expected, request_timeout)
        self._reader = reader

    async def search_text(
        self, query: str, limit: int = 5
    ) -> tuple[RetrievedChunk, ...]:
        return await self._search(
            query,
            limit,
            lambda vector: self._reader.search(vector, self._expected, limit),
        )


class RegistryHybridQuery(_TextQuery):
    """Use one provider per sequential caller. The caller owns its lifecycle."""

    def __init__(
        self,
        provider: OrderedEmbeddingProvider,
        reader: RegistryHybridRetrieval,
        expected: EmbeddingIdentity,
        *,
        request_timeout: float = 60,
    ) -> None:
        super().__init__(provider, expected, request_timeout)
        self._reader = reader

    async def search_text(self, query: str, limit: int = 5) -> tuple[HybridHit, ...]:
        return await self._search(
            query,
            limit,
            lambda vector: self._reader.search(query, vector, self._expected, limit),
        )
