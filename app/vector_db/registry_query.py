"""Sequential raw-text queries with a dedicated, already initialized provider."""

import asyncio
from collections.abc import Sequence
from math import isfinite

from app.vector_db.registry_ingestion import (
    EmbeddingIdentity,
    OrderedEmbeddingProvider,
    ProviderError,
)
from app.vector_db.registry_retrieval import (
    RegistryRetrieval,
    RetrievedChunk,
    _validate_identity,
)
from app.vector_db.registry_staging import _float32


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


class RegistryQuery:
    """Use one provider per sequential caller. The caller owns its lifecycle."""

    def __init__(
        self,
        provider: OrderedEmbeddingProvider,
        reader: RegistryRetrieval,
        expected: EmbeddingIdentity,
        *,
        request_timeout: float = 60,
    ) -> None:
        _validate_identity(expected)
        if (
            type(request_timeout) not in (int, float)
            or not isfinite(request_timeout)
            or request_timeout <= 0
        ):
            raise ValueError("Expected a finite positive timeout in seconds")
        self._provider = provider
        self._reader = reader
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

    async def search_text(
        self, query: str, limit: int = 5
    ) -> tuple[RetrievedChunk, ...]:
        if (
            not isinstance(query, str)
            or len(query) > 4096
            or not query.strip()
            or "\x00" in query
        ):
            raise ValueError("Expected 1–4096 characters of nonblank query text")
        query.encode("utf-8")
        if type(limit) is not int or not 1 <= limit <= 32:
            raise ValueError("Expected an integer limit from 1 to 32")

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
                results = await self._reader.search(vector, self._expected, limit)
            except asyncio.CancelledError:
                if not asyncio.current_task().cancelling():
                    _checkpoint(deadline)
                raise
            except Exception:
                _checkpoint(deadline)
                raise
            _checkpoint(deadline)
            return results
