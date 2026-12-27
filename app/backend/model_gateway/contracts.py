"""Trusted model profiles and typed, single-call provider interfaces."""

from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol, TypeVar


class Operation(StrEnum):
    GENERATE = "generate"
    EMBED = "embed"


class Model(StrEnum):
    """Closed attribution labels. Never construct from untrusted provider text."""

    DEFAULT = "ollama/default-generation"
    LLAMA_BASE = "ollama/llama3.2"
    NOMIC_BASE = "ollama/nomic-embed-text"
    LLAMA = "ollama/llama3.2:latest"
    NOMIC = "ollama/nomic-embed-text:latest"

    @property
    def operation(self) -> Operation:
        if self in (Model.NOMIC, Model.NOMIC_BASE):
            return Operation.EMBED
        return Operation.GENERATE


Input = TypeVar("Input", contravariant=True)
Output = TypeVar("Output", covariant=True)


class GenerationProvider(Protocol[Input, Output]):
    """Keep the caller's native prompt and response types intact."""

    async def generate(self, payload: Input) -> Output: ...


class EmbeddingIdentity(Protocol):
    """Structural view of the registry identity, outside accounting records."""

    @property
    def provider(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    @property
    def model_sha256(self) -> str: ...

    @property
    def dimension(self) -> int: ...


class OrderedEmbeddingProvider(Protocol):
    """One vector per input in order. Identity must match the target index."""

    @property
    def identity(self) -> EmbeddingIdentity: ...

    async def embed(self, texts: tuple[str, ...]) -> Sequence[Sequence[float]]: ...
