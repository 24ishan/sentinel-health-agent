"""Run with python -m tests.evaluation_report for the synthetic Markdown report."""

import asyncio
from collections import Counter
from dataclasses import asdict
from statistics import mean

from tests import retrieval_evaluation as retrieval
from tests.composed_evaluation import run
from tests.evaluation_contract import CASES, Mode, baseline
from tests.evaluation_trace import Exit, Stage, Verdict

RANK_METRICS = ("recall@1", "recall@3", "mrr")
ANSWER_METRICS = (
    "completeness",
    "coverage",
    "precision",
    "correct_abstention_rate",
    "false_abstention_rate",
    "unsupported_answer_rate",
    "joint_rate",
)


def _ratio(n, d):
    return n / d if d else None


def summarize(rows):
    ranked = [r["retrieval"] for r in rows if r["retrieval"] is not None]
    evaluated = [r for r in rows if r["status"] != "operational_failure"]
    supported = [r for r in evaluated if r["required"]]
    unsupported = len(evaluated) - len(supported)
    counts = Counter(r["status"] for r in rows)
    covered = sum(r["covered"] for r in supported)
    required = sum(r["required"] for r in supported)
    relevant = sum(r["relevant"] for r in evaluated)
    verified = sum(r["verified"] for r in evaluated)
    joint = (
        sum(
            r["status"] == "complete" and r["retrieval"]["recall@3"] == 1
            for r in supported
        )
        + counts["correct_abstention"]
    )
    return {
        "cases": len(rows),
        "evaluated": len(evaluated),
        "ranked": len(ranked),
        "answerable": len(supported),
        "unsupported": unsupported,
        "outcomes": dict(counts),
        "covered": covered,
        "required": required,
        "relevant": relevant,
        "verified": verified,
        "joint": joint,
        "joint_rate": _ratio(joint, len(evaluated)),
        **{
            metric: mean(r[metric] for r in ranked) if ranked else None
            for metric in RANK_METRICS
        },
        "completeness": _ratio(counts["complete"], len(supported)),
        "coverage": _ratio(covered, required),
        "precision": _ratio(relevant, verified),
        "correct_abstention_rate": _ratio(counts["correct_abstention"], unsupported),
        "false_abstention_rate": _ratio(counts["false_abstention"], len(supported)),
        "unsupported_answer_rate": _ratio(counts["unsupported_answer"], unsupported),
    }


def compare(reference, candidate):
    """Only compare complete, locally constructed runs with identical protocols."""
    old_trace, old = reference
    new_trace, new = candidate
    ids = tuple(c.id for c in CASES)
    if (
        not baseline(Mode.COMPOSED).compatible_with(old_trace.baseline)
        or not old_trace.baseline.compatible_with(new_trace.baseline)
        or tuple(old) != ids
        or tuple(new) != ids
    ):
        raise ValueError("Incompatible evaluation runs")

    for trace, rows in (reference, candidate):
        observed = {
            (record.span.case_id, record.span.stage.name): str(record.span.stage_id)
            for record in trace.records
        }
        reported = {
            (key, name): stage["stage_id"]
            for key, row in rows.items()
            for name, stage in row["stages"].items()
        }
        if not observed or observed != reported:
            raise ValueError("Mismatched stage observations")
        # close() also permits partial traces. Require a terminal observation
        # for every case, including deliberately scripted operational failures.
        last = {r.span.case_id: r for r in trace.records}
        if not trace.closed or last.keys() != rows.keys():
            raise ValueError("Incomplete evaluation run")
        for case in CASES:
            record = last[case.id]
            status = rows[case.id]["status"]
            if status == "operational_failure":
                if record.span.stage is Stage.SCORE or record.exit not in (
                    Exit.FAILED,
                    Exit.TIMEOUT,
                ):
                    raise ValueError("Missing execution failure")
            else:
                verdict = (
                    Verdict.CORRECT
                    if status == case.expected_answer
                    else Verdict.INCORRECT
                )
                if (
                    record.span.stage is not Stage.SCORE
                    or record.exit is not Exit.RETURNED
                    or record.verdict is not verdict
                ):
                    raise ValueError("Missing or inconsistent scoring result")

    # A generation outage must not erase a successful retrieval measurement.
    ranked = [
        k
        for k in ids
        if old[k]["retrieval"] is not None and new[k]["retrieval"] is not None
    ]
    scored = [
        k
        for k in ids
        if old[k]["status"] != "operational_failure"
        and new[k]["status"] != "operational_failure"
    ]
    changes = {}
    for keys, metrics in ((ranked, RANK_METRICS), (scored, ANSWER_METRICS)):
        before = summarize([old[k] for k in keys])
        after = summarize([new[k] for k in keys])
        for metric in metrics:
            a, b = before[metric], after[metric]
            changes[metric] = dict(
                reference=a,
                candidate=b,
                delta=None if a is None or b is None else b - a,
            )
    expected = {c.id: c.expected_answer for c in CASES}

    def lost(a, b):
        return [
            k
            for k in scored
            if a[k]["status"] == expected[k] and b[k]["status"] != expected[k]
        ]

    def failures(a, b):
        return [
            k
            for k in ids
            if a[k]["status"] != "operational_failure"
            and b[k]["status"] == "operational_failure"
        ]

    return dict(
        ranked_pairs=len(ranked),
        quality_pairs=len(scored),
        metrics=changes,
        regressed=lost(old, new),
        improved=lost(new, old),
        new_failures=failures(old, new),
        recovered=failures(new, old),
    )


async def demo():
    reference = await run(reference=True)
    candidate = await run()
    trace, rows = candidate
    groups = {
        "all": list(rows.values()),
        "primary": [r for r in rows.values() if r["category"] in retrieval.PRIMARY],
    }
    for row in rows.values():
        groups.setdefault(row["category"], []).append(row)
    return dict(
        experiment="Scripted synthetic comparison, no live model measurements",
        run_id=str(trace.run_id),
        reference_id=str(reference[0].run_id),
        identity=asdict(trace.baseline),
        gateway_accounting=None,
        cases=rows,
        groups={k: summarize(group) for k, group in groups.items()},
        comparison=compare(reference, candidate),
    )


def _fmt(value):
    return "—" if value is None else f"{value:.3f}"


def markdown(report):
    groups = report["groups"]
    totals = groups["all"]
    diff = report["comparison"]
    success = (
        f"{totals['joint']}/{totals['evaluated']} successful scored cases"
        if totals["evaluated"]
        else "No scored cases"
    )
    lines = [
        "# Sentinel · Composed evaluation",
        "",
        f"**{report['experiment']}.**",
        "",
        f"Candidate `{report['run_id']}` · Reference `{report['reference_id']}`",
        "",
        f"**{success}** · "
        f"{totals['outcomes'].get('operational_failure', 0)} operational failures across {totals['cases']} attempts.",
        "",
        "Success requires complete evidence and a complete answer, or correct explicit abstention on an unsupported question.",
        "",
        "## Candidate results",
        "",
        "Group | Cases | Ranked | R@1 | R@3 | MRR | Complete | Spans covered | Relevant / verified citations | Correct abstentions | False abstentions | Unsupported answers | Operational failures",
        "---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:",
    ]
    for group, s in groups.items():
        count = Counter(s["outcomes"])
        lines.append(
            " | ".join(
                map(
                    str,
                    [
                        group,
                        s["cases"],
                        s["ranked"],
                        *(_fmt(s[k]) for k in RANK_METRICS),
                        f"{count['complete']}/{s['answerable']}"
                        if s["answerable"]
                        else "—",
                        f"{s['covered']}/{s['required']}" if s["required"] else "—",
                        f"{s['relevant']}/{s['verified']}" if s["verified"] else "—",
                        f"{count['correct_abstention']}/{s['unsupported']}"
                        if s["unsupported"]
                        else "—",
                        count["false_abstention"],
                        count["unsupported_answer"],
                        count["operational_failure"],
                    ],
                )
            )
        )
    lines += [
        "",
        "Primary covers Q7–Q15. Rankings use up to three hits. Quality excludes operational failures per component. A dash means unavailable or inapplicable.",
        "",
        " · ".join(f"{n} {k.replace('_', ' ')}" for k, n in totals["outcomes"].items()),
        "",
        "## Matched regression comparison",
        "",
        f"{diff['ranked_pairs']} paired rankings · {diff['quality_pairs']} paired quality outcomes. Deltas are candidate minus reference. Lower false abstention and unsupported answer rates are better.",
        "",
        "Metric | Reference | Candidate | Delta",
        "---|---:|---:|---:",
    ]
    for metric, values in diff["metrics"].items():
        lines.append(
            " | ".join([metric.replace("_", " "), *map(_fmt, values.values())])
        )
    lines.append("")
    for key in ("regressed", "improved", "new_failures", "recovered"):
        lines.append(
            f"- {key.replace('_', ' ').capitalize()} · {', '.join(diff[key]) or 'none'}"
        )
    lines += [
        "",
        "## Candidate cases",
        "",
        "Stage columns show local microseconds for normal returns, or the observed exit and microseconds. Gateway dispatch, token usage, provider timing and cost are unavailable. No live provider ran.",
        "",
        "ID | Category | Ranking | R@1 | R@3 | MRR | Outcome | Spans | Relevant / verified | Attribution | Retrieve | Generate | Score",
        "---|---|---|---:|---:|---:|---|---:|---:|---|---:|---:|---:",
    ]
    for key, row in report["cases"].items():
        timings = []
        for name in ("RETRIEVE", "GENERATE", "SCORE"):
            stage = row["stages"].get(name)
            if stage is None:
                timings.append("—")
            else:
                label = "" if stage["exit"] == "RETURNED" else stage["exit"] + " "
                timings.append(f"{label}{stage['elapsed_ns'] / 1000:.1f}")
        lines.append(
            " | ".join(
                [
                    key,
                    row["category"],
                    "—"
                    if row["ranking"] is None
                    else " ".join(row["ranking"]) or "empty",
                    *(_fmt((row["retrieval"] or {}).get(k)) for k in RANK_METRICS),
                    row["status"],
                    f"{row['covered']}/{row['required']}"
                    if row["required"] and row["covered"] is not None
                    else "—",
                    f"{row['relevant']}/{row['verified']}" if row["verified"] else "—",
                    ", ".join(row["causes"]) or "—",
                    *timings,
                ]
            )
        )
    lines += ["", "## Protocol", ""]
    lines.extend(f"- {k} · `{v}`" for k, v in report["identity"].items())
    return "\n".join(lines)


if __name__ == "__main__":
    print(markdown(asyncio.run(demo())))
