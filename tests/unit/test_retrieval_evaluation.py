"""Hand-calculated rankings only. No models, readers or database fixtures."""

import pytest

from tests import retrieval_evaluation as ev

A, B, C, D, E, F = ev.CORPUS


def test_frozen_manifest():
    ev.validate_manifest()
    assert ev.fingerprint() == (
        "5d61efe607939d4754043bf1984006a75569144b62f2c92a8895c93d20d0f081"
    )
    assert [(q.id, q.text, q.relevant) for q in ev.QUESTIONS[:6]] == [
        (qid, text, ((doc, 0),)) for qid, text, doc in ev.HISTORICAL
    ]
    assert [q.relevant for q in ev.QUESTIONS[6:]] == [
        (D,),
        (E,),
        (C,),
        (A,),
        (B,),
        (F,),
        (C,),
        (E, F),
        (A, B),
        (),
        (),
        (),
    ]


@pytest.mark.parametrize("field", ["RULES", "DOCUMENTS", "QUESTIONS"])
def test_manifest_drift(monkeypatch, field):
    monkeypatch.setattr(ev, field, getattr(ev, field)[::-1])
    with pytest.raises(ValueError):
        ev.validate_manifest()


@pytest.mark.parametrize(
    "ranking,r3,r1,rr3,hit,rr",
    [
        ((), 0, 0, 0, 0, 0),
        ((C, D), 0, 0, 0, 0, 0),
        ((A,), 0.5, 0.5, 1, 1, 1),
        ((C, A, B), 1, 0, 0.5, 0, 0.5),
        ((C, D, B, A), 0.5, 0, 1 / 3, 0, 1 / 3),
        ((C, D, E, A), 0, 0, 0, 0, 0.25),
        ((B, A), 1, 0.5, 1, 1, 1),
    ],
)
def test_two_labels(ranking, r3, r1, rr3, hit, rr):
    assert ev.score((A, B), ranking) == {
        "recall@3": r3,
        "recall@1": r1,
        "mrr@3": rr3,
        "hit@1": hit,
        "mrr": rr,
    }


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "D1",
        {A},
        (A, A),
        ("D1",),
        (("D7", 0),),
        (("D1", 1),),
        (("D1", False),),
        (("D1", 0.0),),
        (["D1", 0],),
    ],
)
def test_bad_labels_or_results(bad):
    with pytest.raises(ValueError):
        ev.score(bad, (A,))
    with pytest.raises(ValueError):
        ev.score((), bad)


def test_lexical_order():
    assert ev.lexical_ranking(ev.CORPUS, [None] * 6) == ()
    assert ev.lexical_ranking(ev.CORPUS, [3, None, 1, None, 2, None]) == (C, E, A)
    assert ev.lexical_ranking(ev.CORPUS, [6, 5, 4, 3, 2, 1]) == ev.CORPUS[::-1]


@pytest.mark.parametrize(
    "prefix", [(1, 1), (0,), (-1,), (2,), (1, 3), (True,), (1.0,), ("1",)]
)
def test_bad_lexical_positions(prefix):
    with pytest.raises(ValueError):
        ev.lexical_ranking(ev.CORPUS, prefix + (None,) * (6 - len(prefix)))


@pytest.fixture
def batches():
    dense = {q.id: ev.CORPUS for q in ev.QUESTIONS}
    return dense, dense.copy(), dict.fromkeys(dense, (None,) * 6)


@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("failure", ["missing", "extra", "short"])
def test_incomplete_comparison(batches, index, failure):
    batch = batches[index]
    if failure == "missing":
        del batch["Q18"]
    elif failure == "extra":
        batch["Q19"] = batch["Q1"]
    else:
        batch["Q1"] = batch["Q1"][:-1]
    with pytest.raises(ValueError):
        ev.compare(*batches)


def test_macro_groups_and_paired_changes(batches):
    dense, hybrid, ranks = batches
    hybrid["Q7"] = (D, A, B, C, E, F)
    hybrid["Q10"] = (D, B, C, A, E, F)
    hybrid["Q14"] = (E, A, B, C, D, F)
    ranks["Q14"] = (2, None, None, None, None, 1)
    report = ev.compare(dense, hybrid, ranks)
    groups = report["summaries"]
    assert {k: v["count"] for k, v in groups.items()} == {
        "primary": 9,
        "historical": 6,
        "all_answerable": 15,
        "exact": 3,
        "paraphrase": 3,
        "mixed": 3,
    }
    # Natural order covers Q9, Q10, Q11, Q13 and both labels of Q15.
    primary = groups["primary"]
    assert primary["means"]["dense"]["recall@3"] == 5 / 9
    assert primary["means"]["hybrid"]["recall@3"] == 5.5 / 9
    assert primary["means"]["lexical"]["recall@3"] == 1 / 9
    assert groups["historical"]["means"]["dense"]["recall@3"] == 0.5
    assert groups["exact"]["means"]["dense"]["recall@3"] == 1 / 3
    assert groups["mixed"]["means"]["hybrid"]["recall@3"] == 2.5 / 3
    assert primary["paired"]["recall@3"] == {"improved": 2, "regressed": 1, "tied": 6}
    assert primary["paired"]["mrr@3"] == primary["paired"]["recall@3"]
    assert report["individual"]["Q14"]["hybrid"]["recall@1"] == 0.5
    assert report["individual"]["Q14"]["hybrid"]["hit@1"] == 1


def test_unanswerable_rankings_only(batches):
    assert ev.score((), ev.CORPUS) is None
    before = ev.compare(*batches)
    batches[2]["Q17"] = (None, 1, None, None, None, None)
    after = ev.compare(*batches)
    assert after["summaries"] == before["summaries"]
    assert after["individual"] == before["individual"]
    assert len(after["individual"]) == 15
    assert set(after["unanswerable"]) == {"Q16", "Q17", "Q18"}
    assert after["unanswerable"]["Q17"] == {
        "dense": ev.CORPUS,
        "hybrid": ev.CORPUS,
        "lexical": (B,),
    }


@pytest.mark.parametrize("bad", [None, [], "Q1"])
def test_reject_non_mapping(batches, bad):
    with pytest.raises(ValueError):
        ev.compare(bad, *batches[1:])


def test_lexical_requires_complete_unique_hybrid_results():
    for invalid in (ev.CORPUS[:-1], (A, B, C, D, E, E)):
        with pytest.raises(ValueError):
            ev.lexical_ranking(invalid, [None] * len(invalid))
