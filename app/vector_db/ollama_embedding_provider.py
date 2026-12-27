"""Sequential registry adapter for a caller-owned, explicitly configured client."""

import re
from collections.abc import Awaitable, Sequence
from json import JSONDecodeError
from math import isfinite
from typing import TypeVar

import httpx
from ollama import AsyncClient, ListResponse, ResponseError
from pydantic import ValidationError

from app.vector_db.registry_contracts import VECTOR_DIMENSION, _validate_sha256
from app.vector_db.registry_ingestion import (
    EmbeddingIdentity,
    ProviderError,
    TransientProviderError,
)
from app.vector_db.registry_staging import MAX_BATCH

_T = TypeVar("_T")
_TAGGED = re.compile(r"(?:[a-zA-Z0-9][\w.-]*/)*[a-zA-Z0-9][\w.-]*:\w[\w.-]*", re.ASCII)


def _verify_catalog(result: ListResponse, expected: EmbeddingIdentity) -> None:
    models = getattr(result, "models", None)
    if not isinstance(models, (list, tuple)):
        raise ProviderError("Missing Ollama model catalog")
    matches = 0
    for entry in models:
        name = getattr(entry, "model", None)
        digest = getattr(entry, "digest", None)
        if not isinstance(name, str) or not _TAGGED.fullmatch(name):
            raise ProviderError("Invalid Ollama model name")
        try:
            _validate_sha256(digest)
        except ValueError as exc:
            raise ProviderError("Invalid Ollama model digest") from exc
        if name == expected.model_name:
            if digest != expected.model_sha256:
                raise ProviderError("Ollama model digest changed")
            matches += 1
    if matches != 1:
        raise ProviderError("Missing or ambiguous Ollama model")


def _check_timeouts(client: AsyncClient) -> None:
    # ollama 0.6.1 exposes no public timeout accessor. Fail closed on API changes.
    timeout = getattr(getattr(client, "_client", None), "timeout", None)
    if not isinstance(timeout, httpx.Timeout) or any(
        type(value) not in (int, float) or not isfinite(value) or value <= 0
        for value in timeout.as_dict().values()
    ):
        raise ValueError("Configure finite positive HTTPX timeouts for all phases")


async def _request(operation: Awaitable[_T]) -> _T:
    try:
        return await operation
    except httpx.TimeoutException as exc:
        raise TimeoutError("Ollama transport timeout") from exc
    except (ConnectionError, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
        raise TransientProviderError("Ollama connection failed") from exc
    except ResponseError as exc:
        if exc.status_code in (429, 502, 503, 504):
            raise TransientProviderError("Ollama temporarily unavailable") from exc
        raise ProviderError("Ollama request rejected") from exc
    except (JSONDecodeError, ValidationError) as exc:
        raise ProviderError("Malformed Ollama response") from exc


class OllamaEmbeddingProvider:
    """Initialize explicitly before use. Use one instance per sequential caller."""

    def __init__(self, client: AsyncClient, expected: EmbeddingIdentity) -> None:
        if (
            not isinstance(expected, EmbeddingIdentity)
            or expected.provider != "ollama"
            or not isinstance(expected.model_name, str)
            or not _TAGGED.fullmatch(expected.model_name)
            or type(expected.dimension) is not int
            or expected.dimension != VECTOR_DIMENSION
        ):
            raise ValueError("Expected a tagged Ollama model with 768 dimensions")
        _validate_sha256(expected.model_sha256)
        _check_timeouts(client)
        self._client = client
        self._expected = expected
        self._ready = False

    @property
    def identity(self) -> EmbeddingIdentity:
        if not self._ready:
            raise ProviderError("Explicit Ollama initialization required")
        return self._expected

    async def initialize(self) -> None:
        self._ready = False
        await self._verify_model()
        self._ready = True

    async def _verify_model(self) -> None:
        _check_timeouts(self._client)
        result = await _request(self._client.list())
        try:
            _verify_catalog(result, self._expected)
        except ProviderError:
            self._ready = False
            raise

    async def embed(self, texts: tuple[str, ...]) -> Sequence[Sequence[float]]:
        return await self._embed(texts, None)

    async def _embed(self, texts: tuple[str, ...], observer):
        name = self.identity.model_name
        if (
            not isinstance(texts, tuple)
            or not 1 <= len(texts) <= MAX_BATCH
            or any(not isinstance(text, str) or not text.strip() for text in texts)
        ):
            raise ValueError(f"Expected 1–{MAX_BATCH} nonblank texts")
        await self._verify_model()
        if observer is not None:
            observer.begin()
        result = await _request(
            self._client.embed(model=name, input=texts, truncate=False)
        )
        if observer is not None:
            observer.received(result)
        if getattr(result, "model", None) != name:
            self._ready = False
            raise ProviderError("Unverified embedding response model")
        await self._verify_model()
        if observer is not None:
            observer.verified()
        vectors = getattr(result, "embeddings", None)
        if not isinstance(vectors, (list, tuple)) or len(vectors) != len(texts):
            raise ProviderError("Invalid Ollama embedding count")
        # RegistryIngestion validates every vector before staging.
        return vectors
