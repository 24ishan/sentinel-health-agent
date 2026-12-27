"""Offline identities for the shared Phase 10 synthetic cases and experiments."""

import re
from dataclasses import asdict, dataclass
from enum import StrEnum
from hashlib import sha256
from uuid import UUID

from app.vector_db import registry_hybrid
from tests import answer_evaluation as answer
from tests import retrieval_evaluation as retrieval

DATASET_VERSION = 1
COMPOSED_LIMIT = 3
SCRIPT_VERSION = "paired-synthetic-v1"


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    answerable: bool
    expected_retrieval: str
    expected_answer: str
    relevant: tuple[retrieval.Chunk, ...]
    required: tuple[tuple[str, str], ...]


def _case(question):
    supported = bool(question.relevant)
    return Case(
        question.id,
        question.category,
        supported,
        "scored" if supported else "ranking_only",
        "complete" if supported else "correct_abstention",
        question.relevant,
        answer.REQUIRED[question.id],
    )


CASES = tuple(map(_case, retrieval.QUESTIONS))


def _digest(value):
    return sha256(answer.canonical(value).encode("utf-8")).hexdigest()


def _fixed_mapping():
    # E labels are positional. This join is valid only for the frozen context.
    mapping = {}
    pairs = zip(answer.SOURCES.items(), retrieval.DOCUMENTS, strict=True)
    for n, ((key, chunk), (label, text)) in enumerate(pairs, 1):
        if (
            key != f"E{n}"
            or chunk.document_id != UUID(int=n)
            or chunk.display_name != label
            or type(chunk.ordinal) is not int
            or chunk.ordinal != 0
            or chunk.content != text
            or chunk.content_sha256 != sha256(text.encode()).hexdigest()
        ):
            raise ValueError("Invalid fixed evidence mapping")
        mapping[key] = (label, chunk.ordinal)
    return mapping


def dataset_fingerprint(cases=CASES):
    """Accept exactly the ordered v1 cases. Neither Phase 10 digest is data-only."""
    answer.validate()  # Also validates the retrieval manifest and reference spans.
    mapping = _fixed_mapping()
    if type(cases) is not tuple or len(cases) != len(retrieval.QUESTIONS):
        raise ValueError("Expected the complete frozen dataset")
    for case, question in zip(cases, retrieval.QUESTIONS, strict=True):
        if type(case) is not Case or case.id != question.id:
            raise ValueError("Expected each frozen question once in order")
        if (
            type(case.answerable) is not bool
            or case != _case(question)
            or any(type(ordinal) is not int for _, ordinal in case.relevant)
            or {mapping[key] for key, _ in case.required} != set(case.relevant)
        ):
            raise ValueError("Invalid case labels or expectations")
    return _digest(
        {
            "version": DATASET_VERSION,
            "documents": retrieval.DOCUMENTS,
            "questions": [q.text for q in retrieval.QUESTIONS],
            "fixed_sources": mapping,
            "cases": [asdict(case) for case in cases],
        }
    )


class Mode(StrEnum):
    RETRIEVAL = "retrieval_only"
    FIXED = "fixed_context"
    COMPOSED = "retrieval_to_answer"


@dataclass(frozen=True)
class Baseline:
    mode: Mode
    dataset_version: int
    dataset_sha256: str
    scorer_sha256: str
    configuration_sha256: str

    def __post_init__(self):
        if (
            type(self.mode) is not Mode
            or type(self.dataset_version) is not int
            or self.dataset_version < 1
        ):
            raise ValueError("Invalid mode or dataset version")
        for digest in (
            self.dataset_sha256,
            self.scorer_sha256,
            self.configuration_sha256,
        ):
            if type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("Expected a lowercase SHA-256 digest")

    def compatible_with(self, other):
        """Require an exact identity match, including experiment mode."""
        if type(other) is not Baseline or self != other:
            return False
        # Do not accept two identical legacy placeholders relabeled as composed.
        return self.mode is not Mode.COMPOSED or self == baseline(Mode.COMPOSED)


def configuration_fingerprint(mode: Mode) -> str:
    """Hash the declared retrieval settings or exact ordered generation requests."""
    if mode is Mode.RETRIEVAL:
        return _digest(
            {
                "embedding": asdict(retrieval.EXPECTED),
                "input": "raw",
                "truncate": False,
                "readers": ("dense", "hybrid"),
                "limit": 6,
                "lexical": "simple AND",
                "branch_depth": registry_hybrid._DEPTH,
                "rrf_k": registry_hybrid._RRF_K,
            }
        )
    if mode is Mode.FIXED:
        return _digest({"digest": answer.DIGEST, "requests": answer.payloads()})
    if mode is Mode.COMPOSED:
        return _digest(
            {
                "script": SCRIPT_VERSION,
                "limit": COMPOSED_LIMIT,
                "query": "one-hot-768",
                "answer": "ranked-extractive-v1",
            }
        )
    raise ValueError("Expected an evaluation mode")


def baseline(mode: Mode) -> Baseline:
    """Describe the frozen protocols, without running or attesting any experiment."""
    configuration = configuration_fingerprint(mode)
    if mode is Mode.COMPOSED:
        scorer = (
            "composed-v1",
            retrieval.RULES,
            retrieval.PRIMARY,
            answer.RULES,
            "MRR over returned list",
            "empty distinct from explicit abstention",
            "exclude operational failures per component",
            "matched pairs",
        )
    elif mode is Mode.RETRIEVAL:
        scorer = ("retrieval-v1", retrieval.RULES, retrieval.PRIMARY)
    else:
        scorer = ("answer-v1", answer.RULES)
    return Baseline(
        mode, DATASET_VERSION, dataset_fingerprint(), _digest(scorer), configuration
    )
