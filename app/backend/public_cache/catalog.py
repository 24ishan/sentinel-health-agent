"""Closed, synthetic public catalog. Never derive eligibility from request text."""

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from hashlib import sha256
from types import MappingProxyType
from typing import Protocol

from app.backend.model_gateway.contracts import Model


class Question(Enum):
    OPEN = "How do I open the fictional Sentinel postcard gallery?"
    SHOW = "Where can I view the fictional Sentinel postcards?"
    CLOSE = "How do I close the fictional Sentinel postcard gallery?"
    HIDE = "How can I hide the fictional Sentinel postcards?"


class Article(Enum):
    OPEN = "In the fictional demo, select the blue postcard icon."
    CLOSE = "In the fictional demo, select the grey close icon."


APPROVED = MappingProxyType(
    {
        Question.OPEN: Article.OPEN,
        Question.SHOW: Article.OPEN,
        Question.CLOSE: Article.CLOSE,
        Question.HIDE: Article.CLOSE,
    }
)

MAX_AGE = timedelta(hours=1)
LIMIT = len(Question)
Vector = tuple[float, ...]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True, slots=True, kw_only=True)
class Profile:
    namespace: str
    revision: int
    embedding: Model
    embedding_digest: str
    preprocessing: int
    generation: Model
    generation_digest: str
    settings: int
    prompt: int
    output_schema: int
    validation_policy: int
    language: str

    def __post_init__(self):
        versions = (
            self.revision,
            self.preprocessing,
            self.settings,
            self.prompt,
            self.output_schema,
            self.validation_policy,
        )
        if (
            type(self.namespace) is not str
            or self.namespace not in ("postcards-demo", "postcards-preview")
            or type(self.language) is not str
            or self.language not in ("en", "en-GB")
            or self.embedding is not Model.NOMIC
            or self.generation is not Model.LLAMA
            or any(type(v) is not int or not 1 <= v <= 2147483647 for v in versions)
            or any(
                type(d) is not str or not re.fullmatch("[0-9a-f]{64}", d)
                for d in (self.embedding_digest, self.generation_digest)
            )
        ):
            raise ValueError("Unsupported public catalog profile")

    @property
    def fingerprint(self) -> str:
        # Include the reviewed content itself so an omitted version bump fails closed.
        catalog = [(q.name, q.value, a.name, a.value) for q, a in APPROVED.items()]
        data = json.dumps(
            [asdict(self), catalog], sort_keys=True, separators=(",", ":")
        )
        return sha256(data.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Entry:
    profile: Profile
    question: Question
    article: Article
    created: datetime
    expires: datetime

    def valid(self, profile: Profile, now: datetime) -> bool:
        return (
            type(self.profile) is Profile
            and self.profile == profile
            and type(self.question) is Question
            and self.article is APPROVED[self.question]
            and type(self.created) is datetime
            and self.created.utcoffset() is not None
            and type(self.expires) is datetime
            and self.expires.utcoffset() is not None
            and self.created <= now < self.expires
            and self.expires - self.created <= MAX_AGE
        )


@dataclass(frozen=True, slots=True)
class Candidate:
    entry: Entry
    distance: float


class CacheError(Exception):
    """Storage dependency unavailable or malformed data."""


class Store(Protocol):
    async def exact(self, profile: Profile, question: Question) -> Entry | None: ...

    async def nearest(
        self, profile: Profile, vector: Vector
    ) -> tuple[Candidate, ...]: ...

    async def put(self, profile: Profile, entry: Entry, vector: Vector) -> None: ...
