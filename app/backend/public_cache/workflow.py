"""One trusted public-only workload, separate from the application."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from app.backend.model_gateway.accounting import Outcome, Request
from app.backend.model_gateway.execution import Gateway, Route
from app.vector_db.registry_contracts import VECTOR_DIMENSION
from app.vector_db.registry_staging import _float32

from .catalog import (
    APPROVED,
    LIMIT,
    MAX_AGE,
    CacheError,
    Candidate,
    Entry,
    Profile,
    Question,
    Store,
    utc_now,
)


class Decision(StrEnum):
    BYPASS = "bypass"
    INCOMPLETE = "incomplete"
    EXACT = "exact"
    SEMANTIC = "semantic"
    MISS = "miss"


@dataclass(frozen=True, slots=True)
class Report:
    request_id: UUID
    decision: Decision
    outcome: Outcome
    elapsed_seconds: float = 0
    lookup_seconds: float = 0
    rejected_exact: bool = False
    rejected_semantic: int = 0
    storage_failed: bool = False
    avoided_generation: bool = False
    embedding: Request | None = None
    generation: Request | None = None

    @property
    def eligible(self) -> bool:
        return self.decision is not Decision.BYPASS


@dataclass(frozen=True, slots=True)
class Answer:
    report: Report
    text: str | None = field(default=None, repr=False)


def _select(rows, profile, question, threshold, now):
    if type(rows) is not tuple or len(rows) > LIMIT:
        raise CacheError
    matches = []
    for candidate in rows:
        if type(candidate) is not Candidate or type(candidate.distance) not in (
            float,
            int,
        ):
            raise CacheError
        if not 0 <= candidate.distance <= 2:
            raise CacheError
        if 1 - candidate.distance >= threshold:
            matches.append(candidate.entry)
    # One conflicting contender vetoes the entire above-threshold set.
    if any(
        type(entry) is not Entry
        or not entry.valid(profile, now)
        or entry.question is question
        or entry.article is not APPROVED[question]
        for entry in matches
    ):
        return None, len(matches)
    return (matches[0] if matches else None), 0


class PublicFAQ:
    def __init__(
        self,
        store: Store,
        profile: Profile,
        encoder: Route,
        generator: Route,
        *,
        min_similarity: float,
        allow_generation: bool = False,
        utc: Callable[[], datetime] = utc_now,
    ):
        if (
            type(profile) is not Profile
            or type(encoder) is not Route
            or type(generator) is not Route
            or encoder.legacy_unpinned
            or encoder.model is not profile.embedding
            or encoder.digest != profile.embedding_digest
            or encoder.dimension != VECTOR_DIMENSION
            or generator.model is not profile.generation
            or generator.digest != profile.generation_digest
            or type(min_similarity) not in (float, int)
            or not 0 < min_similarity <= 1
            or type(allow_generation) is not bool
        ):
            raise ValueError("Incompatible public FAQ configuration")
        self._closed = False
        self._profile = profile
        self._store = store
        self._threshold = min_similarity
        self._allow = allow_generation
        self._utc = utc
        self._encoder = Gateway(encoder)
        self._generator = Gateway(generator)

    async def aclose(self):
        self._closed = True
        self._encoder.stop_admission()
        self._generator.stop_admission()
        await self._encoder.aclose()
        await self._generator.aclose()

    async def answer(self, question: object, *, deadline: float) -> Answer:
        if type(deadline) not in (int, float) or not -float("inf") < deadline < float(
            "inf"
        ):
            raise ValueError("Invalid public FAQ deadline")
        clock = asyncio.get_running_loop().time
        start = clock()
        profile = self._profile
        report = Report(uuid4(), Decision.INCOMPLETE, Outcome.FAILURE)

        def check():
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if clock() >= deadline:
                raise TimeoutError

        def finish(outcome, text=None, decision=None):
            hit = decision in (Decision.EXACT, Decision.SEMANTIC)
            return Answer(
                replace(
                    report,
                    decision=decision or report.decision,
                    outcome=outcome,
                    elapsed_seconds=clock() - start,
                    avoided_generation=hit and self._allow,
                ),
                text,
            )

        async def lookup(operation, argument):
            nonlocal report
            check()
            began = clock()
            try:
                return await operation(profile, argument)
            finally:
                report = replace(
                    report, lookup_seconds=report.lookup_seconds + (clock() - began)
                )
                check()

        async def model(gateway, payload, name):
            nonlocal report
            check()
            try:
                result = await gateway.run(payload, deadline=deadline)
            except asyncio.CancelledError as exc:
                report = replace(report, **{name: getattr(exc, "gateway_record", None)})
                raise
            report = replace(report, **{name: result.record})
            check()
            return result

        if type(question) is not Question:
            return finish(Outcome.REJECTED, decision=Decision.BYPASS)
        if self._closed:
            return finish(Outcome.REJECTED)

        try:
            async with asyncio.timeout_at(deadline):
                vector = None
                try:
                    exact = await lookup(self._store.exact, question)
                    if exact is not None:
                        if (
                            type(exact) is Entry
                            and exact.question is question
                            and exact.valid(profile, self._utc())
                        ):
                            check()
                            return finish(
                                Outcome.SUCCESS, exact.article.value, Decision.EXACT
                            )
                        report = replace(report, rejected_exact=True)

                    embedded = await model(
                        self._encoder, (question.value,), "embedding"
                    )
                    if embedded.record.outcome is Outcome.CANCELLED:
                        return finish(Outcome.CANCELLED)
                    if (
                        embedded.record.outcome is Outcome.SUCCESS
                        and embedded.record.attempts[-1].effective is profile.embedding
                    ):
                        try:
                            (raw,) = embedded.value
                            vector = _float32(raw)
                        except (ValueError, TypeError):
                            vector = None
                    if vector is not None:
                        rows = await lookup(self._store.nearest, vector)
                        match, rejected = _select(
                            rows, profile, question, self._threshold, self._utc()
                        )
                        report = replace(report, rejected_semantic=rejected)
                        check()
                        if match is not None:
                            return finish(
                                Outcome.SUCCESS, match.article.value, Decision.SEMANTIC
                            )
                except (CacheError, TimeoutError):
                    check()
                    report = replace(report, storage_failed=True)

                check()
                report = replace(report, decision=Decision.MISS)
                if not self._allow:
                    return finish(Outcome.REJECTED)

                generated = await model(self._generator, question.value, "generation")
                if generated.record.outcome is not Outcome.SUCCESS:
                    return finish(generated.record.outcome)
                article = APPROVED[question]
                if (
                    generated.record.attempts[-1].effective is not profile.generation
                    or type(generated.value) is not str
                    or generated.value != article.value
                ):
                    return finish(Outcome.FAILURE)
                if vector is not None and not report.storage_failed:
                    now = self._utc()
                    entry = Entry(profile, question, article, now, now + MAX_AGE)
                    check()
                    try:
                        await self._store.put(profile, entry, vector)
                    except (CacheError, TimeoutError):
                        report = replace(report, storage_failed=True)
                    finally:
                        check()
                check()
                return finish(Outcome.SUCCESS, article.value)
        except asyncio.CancelledError as exc:
            exc.cache_record = finish(Outcome.CANCELLED).report
            raise
        except TimeoutError:
            return finish(Outcome.TIMEOUT)
