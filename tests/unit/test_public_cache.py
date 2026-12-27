"""Fictional postcard FAQ only. All model calls are local async doubles."""

import asyncio
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.backend.model_gateway.accounting import Count, Outcome, Source
from app.backend.model_gateway.contracts import Model
from app.backend.model_gateway.execution import Route
from app.backend.public_cache.catalog import (
    APPROVED,
    MAX_AGE,
    Article,
    CacheError,
    Candidate,
    Entry,
    Profile,
    Question,
)
from app.backend.public_cache.workflow import Decision, PublicFAQ

NOW = datetime(2025, 1, 1, tzinfo=timezone.utc)
PROFILE = Profile(
    namespace="postcards-demo",
    revision=1,
    embedding=Model.NOMIC,
    embedding_digest="a" * 64,
    preprocessing=1,
    generation=Model.LLAMA,
    generation_digest="b" * 64,
    settings=1,
    prompt=1,
    output_schema=1,
    validation_policy=1,
    language="en",
)
VECTOR = (1.0,) + (0.0,) * 767
SECRET = "synthetic-private-marker"


def entry(question=Question.SHOW, **changes):
    return replace(
        Entry(PROFILE, question, APPROVED[question], NOW, NOW + MAX_AGE), **changes
    )


def end(seconds=3):
    return asyncio.get_running_loop().time() + seconds


@pytest.fixture
def demo():
    state = SimpleNamespace(
        now=NOW,
        calls=[],
        answer=Article.OPEN.value,
        vector=VECTOR,
        store=SimpleNamespace(
            exact=AsyncMock(return_value=None),
            nearest=AsyncMock(return_value=()),
            put=AsyncMock(),
        ),
    )

    async def embed(texts, obs):
        state.calls.append(("embed", texts, obs.deadline))
        obs.begin()
        obs.dispatched = True
        obs.effective = Model.NOMIC
        obs.input_tokens = Count(Source.REPORTED, 4)
        return [state.vector]

    async def generate(text, obs):
        state.calls.append(("generate", text, obs.deadline))
        obs.begin()
        obs.dispatched = True
        obs.effective = Model.LLAMA
        return state.answer

    state.encoder = Route(Model.NOMIC, embed, PROFILE.embedding_digest, 768)
    state.generator = Route(Model.LLAMA, generate, PROFILE.generation_digest)

    def build(**kwargs):
        return PublicFAQ(
            state.store,
            PROFILE,
            state.encoder,
            state.generator,
            min_similarity=kwargs.pop("min_similarity", 0.95),
            utc=lambda: state.now,
            **kwargs,
        )

    state.build = build
    return state


def ask(demo, question=Question.OPEN, allow=True):
    async def run():
        faq = demo.build(allow_generation=allow)
        try:
            return await faq.answer(question, deadline=end())
        finally:
            await faq.aclose()

    return asyncio.run(run())


@pytest.mark.parametrize(
    "payload",
    [
        None,
        SECRET,
        Question.OPEN.value,
        True,
        {"public": True, "text": Question.OPEN.value},
        (Question.OPEN, SECRET),
        {"patient": SECRET},
        Article.OPEN,
    ],
)
def test_untrusted_inputs_never_reach_cache_or_models(demo, payload):
    answer = ask(demo, payload)
    assert answer.text is None and not answer.report.eligible
    assert answer.report.decision is Decision.BYPASS
    assert answer.report.outcome is Outcome.REJECTED
    assert not answer.report.avoided_generation
    assert SECRET not in str(asdict(answer.report))
    demo.store.exact.assert_not_awaited()
    demo.store.nearest.assert_not_awaited()
    demo.store.put.assert_not_awaited()
    assert not demo.calls


@pytest.mark.parametrize("allow", [True, False])
def test_exact_hit_no_provider_attempts(demo, allow):
    demo.store.exact.return_value = entry(Question.OPEN)
    answer = ask(demo, allow=allow)
    assert answer.text == Article.OPEN.value
    record = answer.report
    assert record.eligible and record.decision is Decision.EXACT
    assert record.outcome is Outcome.SUCCESS and record.avoided_generation is allow
    assert record.embedding is record.generation is None
    assert 0 <= record.lookup_seconds <= record.elapsed_seconds
    assert not demo.calls
    demo.store.nearest.assert_not_awaited()
    demo.store.put.assert_not_awaited()


def test_semantic_hit_only_charges_embedding(demo):
    demo.store.nearest.return_value = (Candidate(entry(), 0.01),)
    answer = ask(demo)
    assert answer.text == Article.OPEN.value
    record = answer.report
    assert record.decision is Decision.SEMANTIC and record.avoided_generation
    assert record.embedding.attempts[0].input_tokens == Count(Source.REPORTED, 4)
    assert record.embedding.embedding_items == 1 and record.generation is None
    assert record.rejected_semantic == 0
    assert (
        0
        <= record.lookup_seconds + record.embedding.elapsed_seconds
        <= record.elapsed_seconds
    )
    demo.store.exact.assert_awaited_once_with(PROFILE, Question.OPEN)
    demo.store.nearest.assert_awaited_once_with(PROFILE, VECTOR)
    demo.store.put.assert_not_awaited()
    assert len(demo.calls) == 1


@pytest.mark.parametrize(
    "rows,rejected",
    [
        ((Candidate(entry(Question.CLOSE), 0.0),), 1),
        ((Candidate(entry(), 0.001), Candidate(entry(Question.HIDE), 0.002)), 2),
        ((Candidate(entry(article=Article.CLOSE), 0.001),), 1),
        ((Candidate(entry(Question.OPEN), 0.0),), 1),
        ((Candidate(entry(), 0.06),), 0),
        ((Candidate(entry(), float("nan")),), 0),
    ],
)
def test_similarity_cannot_authorize_reuse(demo, rows, rejected):
    demo.store.nearest.return_value = rows
    record = ask(demo).report
    assert record.rejected_semantic == rejected
    assert record.decision is Decision.MISS and not record.avoided_generation
    assert record.outcome is Outcome.SUCCESS and record.generation is not None


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "postcards-preview"},
        {"revision": 2},
        {"embedding_digest": "c" * 64},
        {"preprocessing": 2},
        {"generation_digest": "d" * 64},
        {"settings": 2},
        {"prompt": 2},
        {"output_schema": 2},
        {"validation_policy": 2},
        {"language": "en-GB"},
    ],
)
def test_compatibility_rechecked_for_both_lookups(demo, change):
    other = replace(PROFILE, **change)
    assert other.fingerprint != PROFILE.fingerprint
    demo.store.exact.return_value = entry(Question.OPEN, profile=other)
    demo.store.nearest.return_value = (Candidate(entry(profile=other), 0.0),)
    record = ask(demo).report
    assert record.decision is Decision.MISS and record.rejected_exact
    assert record.rejected_semantic == 1 and not record.avoided_generation
    assert demo.store.put.await_args.args[1].profile is PROFILE


@pytest.mark.parametrize(
    "changes",
    [
        {"article": Article.CLOSE},
        {"article": SECRET},
        {"expires": NOW},
        {"expires": NOW + MAX_AGE + timedelta(seconds=1)},
        {"created": NOW + timedelta(seconds=1)},
        {"created": NOW.replace(tzinfo=None)},
    ],
)
def test_invalid_or_stale_entries_fail_closed(demo, changes):
    demo.store.exact.return_value = entry(Question.OPEN, **changes)
    demo.store.nearest.return_value = (Candidate(entry(**changes), 0.0),)
    answer = ask(demo, allow=False)
    assert answer.report.decision is Decision.MISS
    assert answer.report.rejected_exact and answer.report.rejected_semantic == 1
    assert answer.report.outcome is Outcome.REJECTED and answer.text is None
    assert not answer.report.avoided_generation
    assert SECRET not in repr(answer)


def test_freshness_at_return_and_hit_after_validated_publication(demo):
    saved = {}

    async def write(profile, item, vector):
        assert profile == PROFILE and vector == VECTOR
        saved.setdefault(item.question, item)

    async def read(profile, question):
        return saved.get(question)

    demo.store.exact.side_effect = read
    demo.store.put.side_effect = write
    first = ask(demo)
    assert first.report.decision is Decision.MISS
    assert first.report.generation.outcome is Outcome.SUCCESS
    assert saved[Question.OPEN] == entry(Question.OPEN)
    second = ask(demo)
    assert second.report.decision is Decision.EXACT
    assert first.report.request_id != second.report.request_id
    demo.now += MAX_AGE
    assert ask(demo).report.rejected_exact


def test_default_generation_denied(demo):
    async def run():
        faq = demo.build()
        answer = await faq.answer(Question.OPEN, deadline=end())
        assert answer.report.generation is None and answer.text is None
        assert answer.report.decision is Decision.MISS
        await faq.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("phase", ["exact", "nearest", "put"])
@pytest.mark.parametrize("valid", [False, True])
def test_cache_failure_never_skips_validation(demo, phase, valid):
    getattr(demo.store, phase).side_effect = CacheError(SECRET)
    if not valid:
        demo.answer = SECRET
    answer = ask(demo)
    record = answer.report
    assert record.decision is Decision.MISS
    assert record.outcome is (Outcome.SUCCESS if valid else Outcome.FAILURE)
    assert record.storage_failed is (phase != "put" or valid)
    assert not record.avoided_generation
    assert answer.text == (Article.OPEN.value if valid else None)
    assert SECRET not in repr(answer)
    if not valid or phase != "put":
        demo.store.put.assert_not_awaited()


def test_failed_cache_read_without_generation_permission(demo):
    demo.store.exact.side_effect = CacheError
    assert ask(demo, allow=False).report.outcome is Outcome.REJECTED
    assert not demo.calls


def test_invalid_vector_not_cached(demo):
    demo.vector = (0.0,) * 768
    result = ask(demo)
    assert result.report.decision is Decision.MISS and result.text == Article.OPEN.value
    demo.store.nearest.assert_not_awaited()
    demo.store.put.assert_not_awaited()


@pytest.mark.parametrize(
    "bad",
    [
        {"digest": None, "legacy_unpinned": True},
        {"digest": "d" * 64},
        {"dimension": 512},
    ],
)
def test_deny_unpinned_or_incompatible_embeddings(demo, bad):
    demo.encoder = replace(demo.encoder, **bad)
    with pytest.raises(ValueError):
        ask(demo)


def test_incompatible_generation_and_policy(demo):
    with pytest.raises(ValueError):
        replace(PROFILE, generation=Model.DEFAULT)
    with pytest.raises(ValueError):
        replace(PROFILE, embedding=Model.NOMIC_BASE)
    with pytest.raises(ValueError):
        replace(PROFILE, validation_policy=None)
    demo.generator = replace(demo.generator, digest=None)
    with pytest.raises(ValueError):
        ask(demo)


@pytest.mark.parametrize("value", [True, -1, 0, float("nan"), 1.1])
def test_threshold_validation(demo, value):
    with pytest.raises(ValueError):
        demo.build(min_similarity=value)


def test_accounting_projection_and_one_deadline(demo):
    async def run():
        faq = demo.build(allow_generation=True)
        deadline = end()
        answer = await faq.answer(Question.OPEN, deadline=deadline)
        assert demo.calls == [
            ("embed", (Question.OPEN.value,), deadline),
            ("generate", Question.OPEN.value, deadline),
        ]
        record = answer.report
        assert record.request_id.version == 4 and isinstance(record.request_id, UUID)
        assert (
            record.elapsed_seconds
            >= record.lookup_seconds
            + record.embedding.elapsed_seconds
            + record.generation.elapsed_seconds
        )
        assert Question.OPEN.value not in str(asdict(record))
        assert Article.OPEN.value not in repr(answer)
        assert "embedding" in asdict(record) and VECTOR not in asdict(record).values()
        await faq.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(
    "stage", ["exact", "nearest", "put", "embedding", "generation"]
)
@pytest.mark.parametrize("trigger", ["deadline", "caller"])
def test_interruptions_never_deliver_late_results(demo, stage, trigger):
    async def run():
        started = asyncio.Event()

        async def stall(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if stage == "exact":
                    return entry(Question.OPEN)
                if stage == "nearest":
                    return (Candidate(entry(), 0.0),)
                if stage == "put":
                    raise CacheError
                raise

        if stage == "embedding":
            demo.encoder = replace(demo.encoder, call=stall)
        elif stage == "generation":
            demo.generator = replace(demo.generator, call=stall)
        else:
            getattr(demo.store, stage).side_effect = stall
        faq = demo.build(allow_generation=True)
        task = asyncio.create_task(
            faq.answer(
                Question.OPEN, deadline=end(0.03 if trigger == "deadline" else 3)
            )
        )
        await started.wait()
        if trigger == "caller":
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as error:
                await task
            record = error.value.cache_record
            assert record.outcome is Outcome.CANCELLED
        else:
            result = await task
            assert result.text is None
            record = result.report
            assert record.outcome is Outcome.TIMEOUT
        assert not record.avoided_generation
        assert record.decision is (
            Decision.MISS if stage in ("generation", "put") else Decision.INCOMPLETE
        )
        if stage in ("exact", "nearest", "embedding"):
            assert record.generation is None
        if stage in ("embedding", "generation"):
            assert getattr(record, stage).attempts[0].outcome in (
                Outcome.CANCELLED,
                Outcome.TIMEOUT,
            )
        await faq.aclose()

    asyncio.run(asyncio.wait_for(run(), 2))


def test_expired_before_lookup_and_late_exact_result(demo, monkeypatch):
    async def run():
        loop = asyncio.get_running_loop()
        clock = loop.time
        offset = 0
        monkeypatch.setattr(loop, "time", lambda: clock() + offset)
        faq = demo.build(allow_generation=True)
        result = await faq.answer(Question.OPEN, deadline=end(-1))
        assert result.report.outcome is Outcome.TIMEOUT
        demo.store.exact.assert_not_awaited()

        async def late(*args):
            nonlocal offset
            offset += 5
            return entry(Question.OPEN)

        demo.store.exact.side_effect = late
        late_result = await faq.answer(Question.OPEN, deadline=end())
        assert late_result.report.outcome is Outcome.TIMEOUT
        assert not late_result.report.avoided_generation and late_result.text is None
        assert not demo.calls
        await faq.aclose()

    asyncio.run(run())


def test_duplicate_writers_and_revision_change_during_generation(demo):
    async def run():
        rows = {}
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def write(profile, item, vector):
            rows.setdefault(
                (profile.revision, profile.fingerprint, item.question), item
            )

        async def delayed(payload, obs):
            entered.set()
            await resume.wait()
            obs.dispatched = True
            obs.effective = PROFILE.generation
            return Article.OPEN.value

        demo.store.put.side_effect = write
        old = demo.build(allow_generation=True)
        other = demo.build(allow_generation=True)
        await asyncio.gather(
            *(faq.answer(Question.OPEN, deadline=end()) for faq in (old, other))
        )
        assert len(rows) == 1 and demo.store.put.await_count == 2
        await old.aclose()
        await other.aclose()
        rows.clear()
        demo.generator = replace(demo.generator, call=delayed)
        old = demo.build(allow_generation=True)
        task = asyncio.create_task(old.answer(Question.OPEN, deadline=end()))
        await entered.wait()
        current = replace(PROFILE, revision=2)
        resume.set()
        await task
        await old.aclose()
        assert list(rows) == [(PROFILE.revision, PROFILE.fingerprint, Question.OPEN)]
        assert (current.revision, current.fingerprint, Question.OPEN) not in rows

    asyncio.run(asyncio.wait_for(run(), 2))


def test_closed_workflow_cannot_hit_cache(demo):
    async def run():
        faq = demo.build(allow_generation=True)
        await faq.aclose()
        result = await faq.answer(Question.OPEN, deadline=end())
        assert result.report.outcome is Outcome.REJECTED
        demo.store.exact.assert_not_awaited()
        assert not demo.calls

    asyncio.run(run())


def test_self_cancelled_encoder_stops_generation(demo):
    demo.encoder = replace(
        demo.encoder, call=AsyncMock(side_effect=asyncio.CancelledError)
    )
    report = ask(demo).report
    assert report.outcome is Outcome.CANCELLED
    assert report.embedding.outcome is Outcome.CANCELLED
    assert report.generation is None
    demo.store.nearest.assert_not_awaited()


@pytest.mark.parametrize("stage", ["encoder", "generator"])
def test_unconfirmed_model_never_publishes(demo, stage):
    async def unconfirmed(payload, obs):
        obs.dispatched = True
        return [VECTOR] if stage == "encoder" else Article.OPEN.value

    setattr(demo, stage, replace(getattr(demo, stage), call=unconfirmed))
    result = ask(demo)
    if stage == "encoder":
        demo.store.nearest.assert_not_awaited()
        assert result.text == Article.OPEN.value
    else:
        assert result.report.outcome is Outcome.FAILURE
        assert result.text is None
    demo.store.put.assert_not_awaited()


def test_conflicting_high_similarity_does_not_hide_valid_miss_validation(demo):
    demo.store.nearest.return_value = (Candidate(entry(Question.CLOSE), 0.0),)
    demo.answer = Article.CLOSE.value
    answer = ask(demo)
    assert answer.text is None
    assert answer.report.rejected_semantic == 1
    assert answer.report.outcome is Outcome.FAILURE
    assert not answer.report.avoided_generation
    demo.store.put.assert_not_awaited()
