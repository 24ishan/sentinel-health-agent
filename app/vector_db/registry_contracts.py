"""Immutable inputs for the knowledge registry. No model or database access."""

import json
import re
from dataclasses import asdict, dataclass
from enum import StrEnum
from hashlib import sha256
from uuid import UUID

from app.vector_db.document_preparation import PreparationConfig

VECTOR_DIMENSION = 768


class IndexStatus(StrEnum):
    RESERVED = "RESERVED"
    STAGING = "STAGING"
    READY = "READY"
    FAILED = "FAILED"


def _validate_sha256(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Expected a lowercase hexadecimal SHA-256 digest")


@dataclass(frozen=True, slots=True)
class RevisionIdentity:
    """An explicit document ID scopes a content fingerprint across retries."""

    document_id: UUID
    content_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.document_id, UUID):
            raise TypeError("An explicit document UUID is required")
        _validate_sha256(self.content_sha256)


@dataclass(frozen=True, slots=True, kw_only=True)
class IndexConfiguration:
    """All identity fields are explicit, including the resolved model digest."""

    preparation: PreparationConfig
    parser_name: str
    parser_version: str
    embedding_provider: str
    model_name: str
    model_sha256: str
    dimension: int = VECTOR_DIMENSION

    def __post_init__(self) -> None:
        if not isinstance(self.preparation, PreparationConfig):
            raise TypeError("Expected a PreparationConfig")
        for name in (
            "parser_name",
            "parser_version",
            "embedding_provider",
            "model_name",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError(f"Invalid {name}")
            value.encode("utf-8")
        _validate_sha256(self.model_sha256)
        if type(self.dimension) is not int or self.dimension != VECTOR_DIMENSION:
            raise ValueError("Only 768-dimensional embeddings are supported")

    def canonical_json(self) -> str:
        return json.dumps(
            asdict(self), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )

    @property
    def fingerprint(self) -> str:
        return sha256(self.canonical_json().encode("utf-8")).hexdigest()
