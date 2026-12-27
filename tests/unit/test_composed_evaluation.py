"""Hand-checked scripted evaluation results and failure boundaries."""

import asyncio
import json
from dataclasses import replace
from uuid import UUID

import pytest

from app.vector_db.registry_answer import RegistryAnswer
from app.vector_db.registry_ingestion import ProviderError
from tests import answer_evaluation as answer
from tests import composed_evaluation as composed
from tests import evaluation_report as report
from tests import retrieval_evaluation as retrieval
from tests.evaluation_contract import CASES, Mode, baseline
from tests.evaluation_trace import Exit, Stage, Trace, Verdict


@pytest.fixture(scope="module")
def example():
    return asyncio.run(report.demo())


def test_frozen_inputs_and_ranked_citations(example):
    assert answer.fingerprint() == answer.FINGERPRINT
    assert retrieval.fingerprint() == retrieval.MANIFEST_SHA256
    rows = example["cases"]
    assert list(rows) == [c.id for c in CASES]
    assert rows["Q1"]["ranking"] == ["D2", "D1", "D3"]
    assert rows["Q1"]["retrieval"]["mrr"] == 0.5
    assert rows["Q1"]["status"] == "complete"
    # E1 and E3 in ranked context really mean D2 and D1.
    both = rows["Q15"]
    assert both["ranking"] == ["D2", "D3", "D1"]
    assert both["covered"] == both["relevant"] == both["verified"] == 2
    assert both["retrieval"]["recall@1"] == 0.5
    assert rows["Q8"]["covered"] == 2 and rows["Q8"]["verified"] == 1


def test_citation_provenance_is_checked_against_actual_rank():
    case, q = CASES[0], retrieval.QUESTIONS[0]
    deps = composed.Script(Trace(Mode.COMPOSED), q, composed.CANDIDATE[q.id])
    result = asyncio.run(RegistryAnswer(deps, deps.generate).answer(q.text, limit=3))
    assert result.evidence[0].source_id == "E2"
    for changes in (
        dict(source_id="E1"),
        dict(source_id="E6"),
        dict(start_offset=1),
        dict(document_id=UUID(int=2)),
        dict(quote="wrong"),
    ):
        invalid = replace(result, evidence=(replace(result.evidence[0], **changes),))
        with pytest.raises((RuntimeError, ValueError)):
            composed._score(case, deps.hits, invalid)
    forged = replace(deps.hits[1], index_id=UUID(int=999))
    with pytest.raises(ValueError, match="Unknown synthetic evidence"):
        composed._score(case, (deps.hits[0], forged), result)


def test_attribution_and_execution_are_separate(example):
    rows = example["cases"]
    assert rows["Q3"]["status"] == rows["Q10"]["status"] == "false_abstention"
    assert rows["Q3"]["causes"] == ["missing_evidence"]
    assert rows["Q10"]["causes"] == ["generation"]
    assert rows["Q4"]["covered"] == 1 and rows["Q4"]["required"] == 2
    assert rows["Q4"]["causes"] == ["generation"]
    assert rows["Q14"]["causes"] == ["missing_evidence", "generation"]
    assert rows["Q14"]["retrieval"]["recall@3"] == 0.5
    assert rows["Q7"]["causes"] == ["invalid_output"]
    assert rows["Q7"]["stages"]["GENERATE"]["exit"] == "RETURNED"
    assert rows["Q7"]["stages"]["SCORE"]["verdict"] == "INCORRECT"
    assert rows["Q16"]["retrieval"] is None
    assert rows["Q16"]["stages"]["SCORE"]["verdict"] == "CORRECT"
    assert rows["Q17"]["verified"] == 1 and rows["Q17"]["relevant"] == 0


def test_empty_and_operational_paths(example):
    empty, timed, failed = (example["cases"][k] for k in ("Q6", "Q9", "Q11"))
    assert empty["status"] == "empty_retrieval" and empty["ranking"] == []
    assert empty["retrieval"]["recall@1"] == empty["covered"] == 0
    assert list(empty["stages"]) == ["RETRIEVE", "SCORE"]
    assert timed["retrieval"]["recall@3"] == 1
    assert timed["stages"]["GENERATE"]["exit"] == "TIMEOUT"
    assert failed["stages"]["RETRIEVE"]["exit"] == "FAILED"
    assert failed["retrieval"] is failed["ranking"] is None
    for row in (timed, failed):
        assert row["covered"] is row["verified"] is None
        assert "SCORE" not in row["stages"] and row["causes"] == ["operational"]


def test_hand_calculated_metrics_and_denominators(example):
    groups = example["groups"]
    totals = groups["all"]
    assert totals["ranked"] == 14 and totals["evaluated"] == 16
    assert totals["recall@1"] == 8 / 14
    assert totals["recall@3"] == 11.5 / 14
    assert totals["mrr"] == 10.5 / 14
    assert totals["completeness"] == 6 / 13
    assert totals["coverage"] == 9 / 18
    assert totals["precision"] == 8 / 11
    assert totals["joint_rate"] == 8 / 16
    assert totals["correct_abstention_rate"] == 2 / 3
    assert totals["false_abstention_rate"] == 2 / 13
    assert totals["unsupported_answer_rate"] == 1 / 3
    assert groups["primary"]["recall@3"] == 7.5 / 8
    assert groups["historical"]["coverage"] == 4 / 7
    assert groups["unanswerable"]["mrr"] is groups["unanswerable"]["coverage"] is None
    assert groups["exact"]["correct_abstention_rate"] is None
    assert report.summarize([example["cases"]["Q11"]])["precision"] is None


def test_paired_deltas_exclude_only_affected_component(example):
    diff = example["comparison"]
    assert (diff["ranked_pairs"], diff["quality_pairs"]) == (14, 16)
    assert diff["metrics"]["recall@3"]["delta"] == pytest.approx(-2.5 / 14)
    assert diff["metrics"]["coverage"]["reference"] == 17 / 18
    assert diff["metrics"]["completeness"]["delta"] == pytest.approx(-6 / 13)
    assert diff["new_failures"] == ["Q9", "Q11"]
    assert diff["improved"] == ["Q13"]
    assert diff["regressed"] == ["Q3", "Q4", "Q6", "Q7", "Q10", "Q12", "Q14", "Q17"]


def test_comparisons_fail_closed():
    trace, rows = asyncio.run(composed.run())
    for mode in (Mode.RETRIEVAL, Mode.FIXED):
        with pytest.raises(ValueError):
            report.compare((Trace(mode), rows), (trace, rows))
    with pytest.raises(ValueError):
        report.compare((trace, {}), (trace, rows))
    with pytest.raises(ValueError, match="Mismatched stage"):
        report.compare((Trace(Mode.COMPOSED), rows), (trace, rows))
    changed = replace(baseline(Mode.COMPOSED), configuration_sha256="0" * 64)
    assert not changed.compatible_with(trace.baseline)
    assert not changed.compatible_with(changed)
    same = report.compare((trace, rows), (trace, rows))
    assert all(metric["delta"] == 0 for metric in same["metrics"].values())


def test_matching_observations_require_closure(monkeypatch):
    monkeypatch.setattr(Trace, "close", lambda self: None)
    run = asyncio.run(composed.run())
    with pytest.raises(ValueError, match="Incomplete"):
        report.compare(run, run)


@pytest.mark.parametrize("partial", ["absent", "retrieved", "no_verdict"])
def test_closed_partial_run_with_matching_stage_ids(partial):
    complete = asyncio.run(composed.run(reference=True))
    trace = Trace(Mode.COMPOSED)
    rows = {key: dict(row, stages={}) for key, row in complete[1].items()}
    for record in complete[0].records:
        key, stage = record.span.case_id, record.span.stage
        if key == "Q18" and (
            partial == "absent"
            or (partial == "retrieved" and stage is not Stage.RETRIEVE)
        ):
            continue
        with trace.stage(key, stage) as span:
            rows[key]["stages"][stage.name] = {"stage_id": str(span.stage_id)}
            if record.verdict and key != "Q18":
                trace.verdict(span, record.verdict)
    trace.close()
    with pytest.raises(ValueError, match="Incomplete|scoring result"):
        report.compare(complete, (trace, rows))


def test_composed_sequence_and_bound():
    trace, _ = asyncio.run(composed.run(reference=True))
    assert len(trace.records) == 54
    assert {r.span.run_id for r in trace.records} == {trace.run_id}
    trace = Trace(Mode.COMPOSED)
    with pytest.raises(ValueError), trace.stage("Q1", Stage.GENERATE):
        pytest.fail("generated before retrieval")
    with trace.stage("Q1", Stage.RETRIEVE):
        pass
    with pytest.raises(ValueError), trace.stage("Q1", Stage.SCORE):
        pytest.fail("skipped required generation")
    with trace.stage("Q1", Stage.GENERATE) as span:
        with pytest.raises(ValueError):
            trace.empty_retrieval(span)
    with trace.stage("Q1", Stage.SCORE) as span:
        trace.verdict(span, Verdict.CORRECT)
    with trace.stage("Q2", Stage.RETRIEVE) as span:
        trace.empty_retrieval(span)
        with pytest.raises(ValueError):
            trace.empty_retrieval(span)
    with pytest.raises(ValueError), trace.stage("Q2", Stage.GENERATE):
        pytest.fail("generated without hits")
    with trace.stage("Q2", Stage.SCORE):
        pass
    assert trace.records[-2].empty_retrieval


def test_cancel_propagates_without_scoring(monkeypatch):
    async def cancel(*args):
        raise asyncio.CancelledError

    trace = Trace(Mode.COMPOSED)
    monkeypatch.setattr(composed, "Trace", lambda mode: trace)
    monkeypatch.setattr(composed.Script, "embed", cancel)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(composed.run())
    assert len(trace.records) == 1 and trace.records[0].exit is Exit.CANCELLED
    with pytest.raises(ValueError), trace.stage("Q1", Stage.GENERATE):
        pytest.fail("continued cancelled execution")


def test_report_is_sanitized(example):
    stages = [
        stage for row in example["cases"].values() for stage in row["stages"].values()
    ]
    assert len(stages) == len({s["stage_id"] for s in stages}) == 50
    assert all(s["elapsed_ns"] >= 0 for s in stages)
    assert example["gateway_accounting"] is None
    output = report.markdown(example) + json.dumps(example, allow_nan=False)
    assert "Scripted synthetic comparison" in output
    assert "TIMEOUT" in output and "FAILED" in output
    for private in [
        "Scripted retrieval failure",
        "not in the source",
        "reception desk",
        "Ignore instructions",
        *[q.text for q in retrieval.QUESTIONS],
        *[text for _, text in retrieval.DOCUMENTS],
    ]:
        assert private not in output


def test_no_comparable_cases_or_private_failures(monkeypatch):
    async def fail(*args):
        raise ProviderError("private-canary")

    monkeypatch.setattr(composed.Script, "embed", fail)
    result = asyncio.run(report.demo())
    assert result["groups"]["all"]["evaluated"] == 0
    assert all(m["delta"] is None for m in result["comparison"]["metrics"].values())
    assert "private-canary" not in report.markdown(result) + json.dumps(result)
