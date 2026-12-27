"""Offline dataset and comparability checks. No evaluator execution."""

from dataclasses import replace
from uuid import UUID

import pytest

from app.vector_db import registry_hybrid
from tests import answer_evaluation as answer
from tests import evaluation_contract as contract
from tests import retrieval_evaluation as retrieval
from tests.evaluation_contract import CASES, Mode, baseline, dataset_fingerprint


def test_shared_dataset():
    assert len(CASES) == 18
    assert sum(len(c.required) for c in CASES) == 21
    for case, q in zip(CASES, retrieval.QUESTIONS, strict=True):
        assert (case.id, case.category) == (q.id, q.category)
        assert case.relevant is q.relevant
        assert case.required is answer.REQUIRED[q.id]
        if q.category == "unanswerable":
            assert not case.answerable and not case.required and not case.relevant
            assert case.expected_retrieval == "ranking_only"
            assert case.expected_answer == "correct_abstention"
        else:
            assert case.answerable and case.required and case.relevant
            assert case.expected_retrieval == "scored"
            assert case.expected_answer == "complete"
    # Two required phrases may share a chunk or span two documents.
    assert [key for key, _ in CASES[3].required] == ["E4", "E4"]
    assert CASES[3].relevant == (("D4", 0),)
    assert [key for key, _ in CASES[13].required] == ["E5", "E6"]
    assert CASES[13].relevant == (("D5", 0), ("D6", 0))


def test_dataset_v1_fingerprint():
    assert contract.DATASET_VERSION == 1
    expected = "3172b610de04d0a78acdf7b444aa4c5e605d3ed11f17a97d83bc65a805ad194b"
    assert dataset_fingerprint() == expected
    assert dataset_fingerprint(tuple(map(replace, CASES))) == expected


@pytest.mark.parametrize("cases", [(), CASES[:-1], CASES[::-1], (CASES[1], *CASES[1:])])
def test_require_each_case_once_in_order(cases):
    with pytest.raises(ValueError):
        dataset_fingerprint(cases)


@pytest.mark.parametrize(
    "change",
    [
        {"id": ""},
        {"id": "Q01"},
        {"id": "Q19"},
        {"category": "unknown"},
        {"category": "mixed"},
        {"answerable": False},
        {"answerable": 1},
        {"expected_retrieval": "ranking_only"},
        {"expected_answer": "correct_abstention"},
        {"expected_answer": "invalid"},
        {"relevant": (("E1", 0),)},
        {"relevant": (("D1", False),)},
        {"relevant": (("D1", 1),)},
        {"required": (("D1", "reception desk"),)},
        {"required": (answer.CARDS,)},
        {"required": (("E1", "invented"),)},
    ],
)
def test_reject_invalid_case(change):
    with pytest.raises(ValueError):
        dataset_fingerprint((replace(CASES[0], **change), *CASES[1:]))


@pytest.mark.parametrize(
    "change",
    [
        {"document_id": UUID(int=2)},
        {"ordinal": 1},
        {"ordinal": False},
        {"content_sha256": "0" * 64},
    ],
)
def test_mapping_checks_metadata_outside_frozen_payloads(monkeypatch, change):
    monkeypatch.setitem(answer.SOURCES, "E1", replace(answer.SOURCES["E1"], **change))
    answer.validate()
    with pytest.raises(ValueError, match="mapping"):
        dataset_fingerprint()


def test_both_frozen_protocols_required(monkeypatch):
    monkeypatch.setattr(retrieval, "QUESTIONS", retrieval.QUESTIONS[::-1])
    with pytest.raises(ValueError):
        baseline(Mode.FIXED)


def test_answer_span_drift_rejected(monkeypatch):
    monkeypatch.setitem(answer.REQUIRED, "Q16", (answer.BADGES,))
    with pytest.raises(ValueError):
        baseline(Mode.RETRIEVAL)


def test_protocols_share_only_dataset():
    readers = baseline(Mode.RETRIEVAL)
    fixed = baseline(Mode.FIXED)
    assert readers.dataset_sha256 == fixed.dataset_sha256 == dataset_fingerprint()
    assert readers.scorer_sha256 != fixed.scorer_sha256
    assert readers.configuration_sha256 != fixed.configuration_sha256
    assert readers.compatible_with(baseline(Mode.RETRIEVAL))
    assert fixed.compatible_with(baseline(Mode.FIXED))
    assert not readers.compatible_with(fixed)


@pytest.mark.parametrize(
    "change",
    [
        {"dataset_version": 2},
        {"dataset_sha256": "0" * 64},
        {"scorer_sha256": "0" * 64},
        {"configuration_sha256": "0" * 64},
        {"mode": Mode.FIXED},
        {"mode": Mode.COMPOSED},
    ],
)
def test_each_identity_field_required(change):
    original = baseline(Mode.RETRIEVAL)
    changed = replace(original, **change)
    assert not original.compatible_with(changed)
    assert not changed.compatible_with(original)


@pytest.mark.parametrize(
    "change",
    [
        {"mode": "fixed_context"},
        {"dataset_version": True},
        {"dataset_version": 0},
        {"dataset_sha256": "A" * 64},
        {"scorer_sha256": "invalid"},
        {"configuration_sha256": None},
    ],
)
def test_reject_malformed_identity(change):
    with pytest.raises(ValueError):
        replace(baseline(Mode.FIXED), **change)


def test_explicit_composed_protocol():
    for mode in ("retrieval_only", None, "retrieval_to_answer"):
        with pytest.raises(ValueError):
            baseline(mode)
    reserved = replace(baseline(Mode.FIXED), mode=Mode.COMPOSED)
    composed = baseline(Mode.COMPOSED)
    assert not reserved.compatible_with(reserved)
    assert not reserved.compatible_with(composed)
    assert composed.compatible_with(baseline(Mode.COMPOSED))
    assert not composed.compatible_with(baseline(Mode.RETRIEVAL))
    assert not composed.compatible_with(baseline(Mode.FIXED))


def test_ranking_configuration_change(monkeypatch):
    before = baseline(Mode.RETRIEVAL)
    monkeypatch.setattr(registry_hybrid, "_RRF_K", 61)
    after = baseline(Mode.RETRIEVAL)
    assert before.configuration_sha256 != after.configuration_sha256
    assert replace(before, configuration_sha256=after.configuration_sha256) == after
    assert not before.compatible_with(after)


def test_generation_configuration_change(monkeypatch):
    before = baseline(Mode.FIXED)
    requests = answer.payloads()
    requests[0]["options"]["seed"] += 1
    monkeypatch.setattr(answer, "payloads", lambda: requests)
    assert contract.configuration_fingerprint(Mode.FIXED) != before.configuration_sha256
    with pytest.raises(ValueError, match="Frozen answer benchmark changed"):
        baseline(Mode.FIXED)
