"""Optional sequential routes, using initialized caller-owned registry adapters."""

from collections.abc import Sequence
from contextlib import contextmanager
from weakref import WeakSet

import httpx

from app.vector_db.ollama_embedding_provider import OllamaEmbeddingProvider
from app.vector_db.ollama_evidence_generator import (
    DIGEST,
    MODEL,
    OllamaEvidenceGenerator,
)
from app.vector_db.registry_ingestion import TransientProviderError
from app.vector_db.registry_staging import _float32

from .accounting import Count, Source
from .contracts import Model
from .execution import Observation, Route, TransientError

_busy = WeakSet()


@contextmanager
def _exclusive(adapter):
    # Fail closed even if the same adapter is bound to two loop-local gateways.
    if adapter in _busy:
        raise RuntimeError("Registry adapter already in use")
    _busy.add(adapter)
    try:
        yield
    finally:
        _busy.remove(adapter)


def _count(value):
    if type(value) is int and value >= 0:
        return Count(Source.REPORTED, value)
    return Count()


class _Observer:
    def __init__(self, observation: Observation, model: Model):
        self.observation = observation
        self.model = model

    def begin(self):
        self.observation.begin()

    def received(self, response):
        obs = self.observation
        obs.dispatched = True
        obs.input_tokens = _count(getattr(response, "prompt_eval_count", None))
        if self.model is Model.LLAMA:
            obs.output_tokens = _count(getattr(response, "eval_count", None))
        duration = getattr(response, "total_duration", None)
        if type(duration) is int and 0 <= duration < 2**63:
            obs.provider_seconds = duration / 1_000_000_000
        obs.check()

    def verified(self):
        self.observation.effective = self.model


def embeddings(
    adapter: OllamaEmbeddingProvider,
) -> Route[tuple[str, ...], Sequence[Sequence[float]]]:
    identity = adapter.identity
    if identity.model_name != "nomic-embed-text:latest":
        raise ValueError("Unsupported embedding profile")

    async def call(texts, observation):
        observation.output_tokens = Count(Source.NA)
        with _exclusive(adapter):
            if adapter.identity != identity:
                raise ValueError("Embedding identity changed")
            try:
                vectors = await adapter._embed(
                    texts, _Observer(observation, Model.NOMIC)
                )
            except TransientProviderError:
                if observation.dispatched is True:
                    raise
                raise TransientError from None
            for vector in vectors:
                _float32(vector)
            return vectors

    return Route(Model.NOMIC, call, identity.model_sha256, identity.dimension)


def evidence(adapter: OllamaEvidenceGenerator) -> Route[tuple[str, str], str]:
    if Model.LLAMA.value != f"ollama/{MODEL}":
        raise ValueError("Unsupported generation profile")

    async def call(payload, observation):
        if (
            type(payload) is not tuple
            or len(payload) != 2
            or any(type(s) is not str for s in payload)
        ):
            raise ValueError("Expected separate instructions and data")
        with _exclusive(adapter):
            try:
                return await adapter._generate(
                    *payload, _Observer(observation, Model.LLAMA)
                )
            except httpx.TimeoutException:
                raise TimeoutError from None

    return Route(Model.LLAMA, call, DIGEST)
