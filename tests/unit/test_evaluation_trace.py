"""Local trace lifecycle and privacy checks with synthetic metadata only."""

import asyncio
from dataclasses import FrozenInstanceError, fields, replace
from uuid import uuid4

import pytest

from app.backend.model_gateway.accounting import (
    Attempt,
    Count,
    Outcome,
    Request,
    Source,
)
from app.backend.model_gateway.contracts import Model, Operation
from app.backend.orchestration.audit import project_turn
from app.backend.orchestration.contracts import Outcome as TurnResult, Status
from tests import evaluation_trace as tracing
from tests.evaluation_contract import CASES, Mode, baseline
from tests.evaluation_trace import Exit, Stage, Trace, Verdict

PRIVATE = "synthetic-private-canary"
SUCCESS = Attempt(
    ordinal=1,
    outcome=Outcome.SUCCESS,
    dispatched=True,
    elapsed_seconds=0.5,
    provider_seconds=0.4,
    input_tokens=Count(Source.REPORTED, 0),
)


def request(**changes):
    return replace(
        Request(
            request_id=uuid4(),
            operation=Operation.GENERATE,
            requested=Model.DEFAULT,
            outcome=Outcome.SUCCESS,
            elapsed_seconds=1.0,
            attempts=(SUCCESS,),
        ),
        **changes,
    )


def audit():
    return project_turn(uuid4(), TurnResult(Status.SUCCESS, 1, 1, 0, (), PRIVATE))


def test_execution_and_judgment_are_separate(monkeypatch):
    trace = Trace(Mode.FIXED)
    assert trace.baseline.compatible_with(baseline(Mode.FIXED))
    turn, model = audit(), request()
    ticks = iter([10, 2_000_000_010, 3_000_000_000, 3_000_000_007])
    monkeypatch.setattr(tracing, "monotonic_ns", lambda: next(ticks))
    with trace.stage("Q1", Stage.GENERATE) as execution:
        trace.turn(execution, turn)
        trace.gateway(execution, model)
        assert not trace.records
    with trace.stage("Q1", Stage.SCORE) as scoring:
        trace.verdict(scoring, Verdict.INCORRECT)
    trace.close()
    first, second = trace.records
    assert first.span is execution and second.span is scoring
    assert execution.run_id == scoring.run_id == trace.run_id
    assert execution.case_id == scoring.case_id == "Q1"
    ids = {
        trace.run_id,
        execution.stage_id,
        scoring.stage_id,
        turn.operation_id,
        model.request_id,
    }
    assert len(ids) == 5 and all(key.version == 4 for key in ids)
    assert first.exit is second.exit is Exit.RETURNED
    assert first.turn == turn and first.request.request_id == model.request_id
    assert first.verdict is None and second.verdict is Verdict.INCORRECT
    assert second.request is second.turn is None
    assert (first.elapsed_ns, second.elapsed_ns) == (2_000_000_000, 7)
    assert first.request.elapsed_seconds == 1 and first.request.queue_seconds is None
    (attempt,) = first.request.attempts
    assert attempt.elapsed_seconds == 0.5 and attempt.provider_seconds == 0.4
    assert attempt.input_tokens == Count(Source.REPORTED, 0)
    assert attempt.output_tokens == Count(Source.UNKNOWN)
    with pytest.raises(FrozenInstanceError):
        first.verdict = Verdict.CORRECT


def test_returned_request_can_fail_after_provider_success():
    trace = Trace(Mode.FIXED)
    with trace.stage("Q1", Stage.GENERATE) as span:
        trace.gateway(span, request(outcome=Outcome.FAILURE))
    (row,) = trace.records
    assert row.exit is Exit.RETURNED and row.verdict is None
    assert row.request.outcome is Outcome.FAILURE
    assert row.request.attempts[0].outcome is Outcome.SUCCESS
    with pytest.raises(ValueError), trace.stage("Q1", Stage.SCORE):
        pytest.fail("scored failed request")


@pytest.mark.parametrize(
    "error,terminal", [(RuntimeError, Exit.FAILED), (TimeoutError, Exit.TIMEOUT)]
)
def test_exception_propagates_without_content(error, terminal, capsys, caplog):
    trace = Trace(Mode.FIXED)
    failure = error(PRIVATE)
    with pytest.raises(error) as caught, trace.stage("Q2", Stage.GENERATE):
        raise failure
    assert caught.value is failure
    (row,) = trace.records
    assert row.exit is terminal and row.elapsed_ns >= 0
    assert row.turn is row.request is row.verdict is None
    assert PRIVATE not in repr(row) + caplog.text + str(capsys.readouterr())
    with pytest.raises(ValueError), trace.stage("Q2", Stage.SCORE):
        pytest.fail("scored failed execution")


@pytest.mark.parametrize("timeout", [False, True])
def test_async_interruption_without_a_returned_turn(timeout):
    trace = Trace(Mode.FIXED)
    terminal = Outcome.TIMEOUT if timeout else Outcome.CANCELLED
    attempt = Attempt(
        ordinal=1, outcome=Outcome.CANCELLED, dispatched=None, elapsed_seconds=0.1
    )

    async def execute():
        with trace.stage("Q3", Stage.GENERATE) as span:
            try:
                async with asyncio.timeout(0 if timeout else None):
                    if not timeout:
                        asyncio.current_task().cancel(PRIVATE)
                    await asyncio.sleep(0)
            except (asyncio.CancelledError, TimeoutError):
                trace.gateway(span, request(outcome=terminal, attempts=(attempt,)))
                raise

    with pytest.raises(TimeoutError if timeout else asyncio.CancelledError):
        asyncio.run(execute())
    trace.close()
    (row,) = trace.records
    assert row.exit is (Exit.TIMEOUT if timeout else Exit.CANCELLED)
    assert row.turn is row.verdict is None and PRIVATE not in repr(row)
    assert row.request.outcome is terminal
    (observation,) = row.request.attempts
    assert observation.outcome is Outcome.CANCELLED
    assert observation.dispatched is observation.provider_seconds is None


def test_dispatch_and_retry_order():
    trace = Trace(Mode.RETRIEVAL)
    attempts = tuple(
        Attempt(
            ordinal=i, outcome=Outcome.FAILURE, dispatched=dispatch, elapsed_seconds=0.1
        )
        for i, dispatch in enumerate((False, None, True), 1)
    ) + (replace(SUCCESS, ordinal=4, fallback=True, output_tokens=Count(Source.NA)),)
    with trace.stage("Q4", Stage.RETRIEVE) as span:
        trace.gateway(
            span,
            request(
                operation=Operation.EMBED, requested=Model.NOMIC, attempts=attempts
            ),
        )
    (row,) = trace.records
    assert [a.dispatched for a in row.request.attempts] == [False, None, True, True]
    assert [a.fallback for a in row.request.attempts] == [False, False, False, True]
    assert row.request.attempts[-1].output_tokens == Count(Source.NA)
    with trace.stage("Q4", Stage.SCORE) as scoring:
        with pytest.raises(ValueError):
            trace.verdict(scoring, Verdict.CORRECT)
    assert trace.records[-1].verdict is None


@pytest.mark.parametrize(
    "terminal", [Outcome.REJECTED, Outcome.OVERLOADED, Outcome.TIMEOUT]
)
def test_no_attempt_is_distinct_from_no_snapshot(terminal):
    trace = Trace(Mode.FIXED)
    with trace.stage("Q1", Stage.GENERATE) as span:
        trace.gateway(span, request(outcome=terminal, attempts=()))
    with trace.stage("Q2", Stage.GENERATE):
        pass
    observed, missing = trace.records
    assert observed.request.outcome is terminal and observed.request.attempts == ()
    assert missing.request is None


def test_reject_wrong_owner_stale_handles_and_duplicate_identifiers():
    left, right = Trace(Mode.FIXED), Trace(Mode.FIXED)
    turn, model = audit(), request()
    with (
        left.stage("Q1", Stage.GENERATE) as span,
        right.stage("Q1", Stage.GENERATE) as other,
    ):
        assert span.run_id != other.run_id
        for invalid in (None, other, replace(span)):
            with pytest.raises(ValueError):
                left.gateway(invalid, model)
        left.turn(span, turn)
        for key in (turn.operation_id, span.stage_id, left.run_id):
            with pytest.raises(ValueError):
                left.gateway(span, replace(model, request_id=key))
        left.gateway(span, model)
        with pytest.raises(ValueError):
            left.turn(span, audit())
        with pytest.raises(ValueError):
            left.gateway(span, request())
    with left.stage("Q2", Stage.GENERATE) as second:
        with pytest.raises(ValueError):
            left.turn(span, audit())
        with pytest.raises(ValueError):
            left.turn(second, turn)
        with pytest.raises(ValueError):
            left.gateway(second, model)
    with pytest.raises(ValueError):
        left.turn(None, turn)
    assert left.records[-1].turn is left.records[-1].request is None


def test_stage_order_mode_and_closure():
    with pytest.raises(ValueError):
        Trace("retrieval_to_answer")
    trace = Trace(Mode.FIXED)
    for case, stage in [
        (PRIVATE, Stage.GENERATE),
        ("Q1", Stage.RETRIEVE),
        ("Q1", Stage.SCORE),
        ("Q1", PRIVATE),
    ]:
        with pytest.raises(ValueError), trace.stage(case, stage):
            pytest.fail("invalid stage")
    with trace.stage("Q1", Stage.GENERATE) as span:
        with pytest.raises(ValueError):
            trace.close()
        with pytest.raises(ValueError), trace.stage("Q2", Stage.GENERATE):
            pytest.fail("overlap")
        with pytest.raises(ValueError):
            trace.verdict(span, Verdict.CORRECT)
        with pytest.raises(ValueError):
            trace.gateway(
                span, request(operation=Operation.EMBED, requested=Model.NOMIC)
            )
    with pytest.raises(ValueError), trace.stage("Q2", Stage.SCORE):
        pytest.fail("wrong case")
    with pytest.raises(TimeoutError), trace.stage("Q1", Stage.SCORE) as score:
        with pytest.raises(ValueError):
            trace.turn(score, audit())
        trace.verdict(score, Verdict.CORRECT)
        with pytest.raises(ValueError):
            trace.verdict(score, Verdict.INCORRECT)
        raise TimeoutError
    assert trace.records[-1].verdict is None
    trace.close()
    with pytest.raises(ValueError):
        trace.close()
    with pytest.raises(ValueError), trace.stage("Q2", Stage.GENERATE):
        pytest.fail("closed trace")


def test_bounded_by_dataset_and_gateway_policy():
    trace = Trace(Mode.FIXED)
    for case in CASES:
        with trace.stage(case.id, Stage.GENERATE) as span:
            if case.id == "Q1":
                attempts = tuple(
                    Attempt(
                        ordinal=i,
                        outcome=Outcome.FAILURE,
                        dispatched=False,
                        elapsed_seconds=0.1,
                    )
                    for i in range(1, 6)
                )
                for batch in (attempts[:4], attempts):
                    with pytest.raises(ValueError):
                        trace.gateway(
                            span, request(outcome=Outcome.FAILURE, attempts=batch)
                        )
                with pytest.raises(ValueError):
                    trace.gateway(span, request(queue_seconds=0.75))
            trace.gateway(span, request())
        with trace.stage(case.id, Stage.SCORE):
            pass
    before = trace.records
    assert len(before) == 36
    for key, stage in [
        ("Q1", Stage.GENERATE),
        ("Q18", Stage.SCORE),
        ("Q19", Stage.GENERATE),
    ]:
        with pytest.raises(ValueError), trace.stage(key, stage):
            pytest.fail("exceeded bound")
    assert trace.records == before


def test_only_typed_content_free_metadata(capsys, caplog):
    trace = Trace(Mode.FIXED)
    raw = dict.fromkeys(
        (
            "prompt",
            "answer",
            "quote",
            "embedding",
            "tool",
            "patient",
            "credentials",
            "response",
        ),
        PRIVATE,
    )
    with trace.stage("Q1", Stage.GENERATE) as span:
        for bad in (raw, PRIVATE, TurnResult(Status.SUCCESS, 1, 1, 0, (), PRIVATE)):
            for attach in (trace.turn, trace.gateway):
                with pytest.raises(ValueError) as exc:
                    attach(span, bad)
                assert PRIVATE not in str(exc.value)
        trace.turn(span, audit())
        trace.gateway(span, request())
    with trace.stage("Q1", Stage.SCORE) as score:
        with pytest.raises(ValueError):
            trace.verdict(score, PRIVATE)
    row = trace.records[0]
    assert {f.name for f in fields(row.request)} == {
        "request_id",
        "operation",
        "outcome",
        "elapsed_seconds",
        "queue_seconds",
        "attempts",
    }
    assert {f.name for f in fields(row.request.attempts[0])} == {
        "outcome",
        "dispatched",
        "fallback",
        "elapsed_seconds",
        "provider_seconds",
        "input_tokens",
        "output_tokens",
    }
    with pytest.raises(AttributeError):
        trace.metadata = raw
    retained = tuple(getattr(trace, name) for name in trace.__slots__)
    assert PRIVATE not in repr(retained) + caplog.text + str(capsys.readouterr())
