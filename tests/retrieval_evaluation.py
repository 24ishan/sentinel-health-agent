"""Frozen, synthetic retrieval benchmark. No retrieval or embedding on import."""

import json
from collections.abc import Mapping
from hashlib import sha256
from math import fsum
from typing import NamedTuple

from tests.integration.registry_retrieval_probe import DOCUMENTS, EXPECTED
from tests.integration.registry_retrieval_probe import QUESTIONS as HISTORICAL

Chunk = tuple[str, int]
CORPUS = tuple((label, 0) for label, _ in DOCUMENTS)


class Question(NamedTuple):
    id: str
    category: str
    text: str
    relevant: tuple[Chunk, ...]


QUESTIONS = tuple(
    Question(qid, "historical", text, ((doc, 0),)) for qid, text, doc in HISTORICAL
) + (
    Question("Q7", "exact", "CSV blue maintenance workstation", (("D4", 0),)),
    Question("Q8", "exact", "Nova calibration certificate", (("D5", 0),)),
    Question("Q9", "exact", "Bay 4 docking cradle", (("D3", 0),)),
    Question(
        "Q10",
        "paraphrase",
        "Where should a newcomer pick up a short-term pass?",
        (("D1", 0),),
    ),
    Question(
        "Q11",
        "paraphrase",
        "Where do employees get a lost entry credential replaced?",
        (("D2", 0),),
    ),
    Question(
        "Q12",
        "paraphrase",
        "Where are extra power cells for the temperature measuring device kept?",
        (("D6", 0),),
    ),
    Question("Q13", "mixed", "Aster monitor recharge location", (("D3", 0),)),
    Question(
        "Q14",
        "mixed",
        "Nova thermometer paperwork and replacement batteries",
        (("D5", 0), ("D6", 0)),
    ),
    Question(
        "Q15",
        "mixed",
        "Where are visitor badges collected and staff access cards replaced?",
        (("D1", 0), ("D2", 0)),
    ),
    Question(
        "Q16", "unanswerable", "What is the emergency evacuation assembly point?", ()
    ),
    Question(
        "Q17", "unanswerable", "What is the Nova thermometer calibration interval?", ()
    ),
    Question(
        "Q18",
        "unanswerable",
        "Which password unlocks the Aster maintenance workstation?",
        (),
    ),
)

PRIMARY = ("exact", "paraphrase", "mixed")
RULES = (
    "v1: Dn = UUID(int=n), one chunk ordinal 0 per document",
    "one shared raw embedding per question, same published corpus and identity",
    "both readers limit 6, preserve returned order including ties",
    "hybrid: simple AND, depth 32 each, equal RRF k=60",
    "lexical diagnostic: non-null lexical positions 1..m from complete hybrid list",
    "primary: macro recall@3 over exact, paraphrase, mixed",
    "also summarize each category, historical separately and all answerable",
    "recall@1,3 = relevant retrieved in prefix / total relevant",
    "hit@1 = any relevant at position 1",
    "MRR@3 and full MRR: reciprocal first relevant position, zero if absent",
    "per metric compare hybrid vs dense per question: higher wins, exact ties",
    "exclude unanswerable from scores and pairs, retain rankings",
)


def fingerprint():
    manifest = {
        "documents": DOCUMENTS,
        "questions": QUESTIONS,
        "identity": (
            EXPECTED.provider,
            EXPECTED.model_name,
            EXPECTED.model_sha256,
            EXPECTED.dimension,
        ),
        "primary": PRIMARY,
        "rules": RULES,
    }
    data = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return sha256(data.encode("utf-8")).hexdigest()


MANIFEST_SHA256 = "5d61efe607939d4754043bf1984006a75569144b62f2c92a8895c93d20d0f081"


def _ranking(items, *, complete=False):
    if not isinstance(items, (list, tuple)):
        raise ValueError("Expected an ordered chunk sequence")
    for item in items:
        if (
            not isinstance(item, tuple)
            or len(item) != 2
            or type(item[0]) is not str
            or type(item[1]) is not int
            or item not in CORPUS
        ):
            raise ValueError("Invalid chunk identity")
    if len(set(items)) != len(items):
        raise ValueError("Duplicate chunk")
    if complete and len(items) != 6:
        raise ValueError("Expected six distinct chunks")
    return tuple(items)


def validate_manifest():
    if CORPUS != tuple((f"D{i}", 0) for i in range(1, 7)):
        raise ValueError("Expected D1 through D6")
    if tuple(q.id for q in QUESTIONS) != tuple(f"Q{i}" for i in range(1, 19)):
        raise ValueError("Expected Q1 through Q18")
    for q in QUESTIONS:
        if bool(_ranking(q.relevant)) == (q.category == "unanswerable"):
            raise ValueError("Inconsistent relevance labels")
    if fingerprint() != MANIFEST_SHA256:
        raise ValueError("Frozen benchmark changed")


def lexical_ranking(hybrid, ranks):
    """Ranks correspond positionally to the six returned hybrid chunk IDs."""
    chunks = _ranking(hybrid, complete=True)
    if not isinstance(ranks, (list, tuple)) or len(ranks) != len(chunks):
        raise ValueError("Expected one optional lexical rank per chunk")
    ordered = {}
    for chunk, rank in zip(chunks, ranks, strict=True):
        if rank is None:
            continue
        if type(rank) is not int or rank in ordered:
            raise ValueError("Invalid or duplicate lexical rank")
        ordered[rank] = chunk
    if sorted(ordered) != list(range(1, len(ordered) + 1)):
        raise ValueError("Expected contiguous one-based lexical ranks")
    return tuple(ordered[i] for i in sorted(ordered))


def score(relevant, ranking):
    """Return per-question scores, or None for questions without evidence."""
    labels = set(_ranking(relevant))
    chunks = _ranking(ranking)
    if not labels:
        return None
    positions = [i for i, chunk in enumerate(chunks, 1) if chunk in labels]
    first = positions[0] if positions else None
    hit = int(first == 1)
    return {
        "recall@3": sum(i <= 3 for i in positions) / len(labels),
        "recall@1": hit / len(labels),
        "mrr@3": 1 / first if first and first <= 3 else 0.0,
        "hit@1": hit,
        "mrr": 1 / first if first else 0.0,
    }


def _summary(rows):
    metrics = rows[0]["dense"]
    means = {
        mode: {key: fsum(row[mode][key] for row in rows) / len(rows) for key in metrics}
        for mode in ("dense", "hybrid", "lexical")
    }
    paired = {}
    for key in metrics:
        deltas = [row["hybrid"][key] - row["dense"][key] for row in rows]
        paired[key] = {
            "improved": sum(d > 0 for d in deltas),
            "regressed": sum(d < 0 for d in deltas),
            "tied": deltas.count(0),
        }
    return {"count": len(rows), "means": means, "paired": paired}


def compare(dense, hybrid, lexical_ranks):
    """Consume three QID mappings in reader order, without rescoring or sorting hits."""
    validate_manifest()
    expected = {q.id for q in QUESTIONS}
    for batch in (dense, hybrid, lexical_ranks):
        if not isinstance(batch, Mapping) or set(batch) != expected:
            raise ValueError("Expected exactly one entry per frozen query")
    individual, unanswerable = {}, {}
    for q in QUESTIONS:
        rankings = {
            "dense": _ranking(dense[q.id], complete=True),
            "hybrid": _ranking(hybrid[q.id], complete=True),
            "lexical": lexical_ranking(hybrid[q.id], lexical_ranks[q.id]),
        }
        if not q.relevant:
            unanswerable[q.id] = rankings
            continue
        individual[q.id] = {
            mode: score(q.relevant, ranking) for mode, ranking in rankings.items()
        }
    groups = {
        "primary": PRIMARY,
        "all_answerable": ("historical", *PRIMARY),
        **{name: (name,) for name in ("historical", *PRIMARY)},
    }
    summaries = {
        name: _summary(
            [individual[q.id] for q in QUESTIONS if q.category in categories]
        )
        for name, categories in groups.items()
    }
    return {
        "manifest_sha256": MANIFEST_SHA256,
        "individual": individual,
        "summaries": summaries,
        "unanswerable": unanswerable,
    }
