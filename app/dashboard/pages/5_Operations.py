"""Local, read-only operations workspace. No clinical payloads or active probes."""

import json
from datetime import timezone
from pathlib import Path

import streamlit as st

from app.dashboard import operations
from app.operations import STATES, Overview

st.set_page_config(page_title="Operations · Sentinel", page_icon="📡", layout="wide")
st.title("Operations")
view = st.radio(
    "Workspace",
    ["Overview", "Alert explorer", "Evaluation & benchmarks"],
    horizontal=True,
    label_visibility="visible",
)


def metrics(*items):
    for column, (label, value) in zip(st.columns(len(items)), items):
        column.metric(label, value, border=True)


def state_label(state):
    return state.replace("_", " ").capitalize()


def pipeline(data: Overview):
    st.success(
        f"Live snapshot · API and database responded · {data.observed_at:%F %T %Z}"
    )
    st.caption(
        "All retained alerts at the time of this read. Submit again to refresh. "
        "Open Alert explorer for individual attempts."
    )
    metrics(
        ("Alerts", data.alerts),
        ("Waiting or retrying", data.pending + data.retry_pending),
        ("Enrichment claims", data.attempts),
        ("Ingestion rejections", data.rejections),
    )
    if not data.alerts:
        st.info("No persisted alerts. Rejections are counted separately.")
        return

    st.subheader("Enrichment state")
    for state in STATES:
        count = getattr(data, state)
        label = state_label(state)
        st.progress(count / data.alerts, text=f"{label} · {count:,} of {data.alerts:,}")
    st.caption(
        "Legacy alerts predate tracking and have no timeline. Claims include retries. "
        "A pending count alone cannot establish worker availability."
    )


def overview():
    st.subheader("Alert pipeline")
    st.caption("Live database snapshot · Read on demand with your Operations phrase.")
    if not operations.enabled():
        st.info("Disabled · See docs/operations.md to enable local snapshots.")
    else:
        with st.form("snapshot", clear_on_submit=True):
            phrase = st.text_input(
                "Temporary Operations phrase", type="password", max_chars=128
            )
            submitted = st.form_submit_button("Read snapshot", type="primary")
        if submitted:
            try:
                pipeline(operations.snapshot(phrase))
            except operations.SnapshotError as error:
                st.error(str(error))
        else:
            st.caption("Unobserved · Submit once for a fresh read from PostgreSQL.")

    st.divider()
    st.markdown("**Unobserved** · Kafka lag, worker liveness and model availability")
    st.caption("This page sends no broker, retrieval or inference probes.")


def stamp(value):
    if value is None:
        return "Unobserved"
    if value.tzinfo is None:
        return f"{value.isoformat(' ')} (zone unspecified)"
    return value.astimezone(timezone.utc).isoformat(" ").replace("+00:00", " UTC")


OUTCOMES = {
    "PENDING": "Awaiting enrichment.",
    "PROCESSING": "Claim recorded. The lease deadline does not confirm worker activity.",
    "RETRY_PENDING": "Retry scheduled. Execution remains unconfirmed.",
    "FAILED": "Terminal failure.",
    "COMPLETED": "Enrichment saved. Clinical quality is unassessed.",
}


def elapsed(ns):
    if ns is None:
        return "Unobserved"
    if 0 < ns < 1_000:
        return "<0.001 ms"
    return f"{ns / 1_000_000:,.3f} ms"


def measured(value):
    return "Unobserved" if value is None else str(value)


def attempt_details(entry, enabled):
    detail = entry.details
    if not enabled:
        st.caption(
            "Detail reads disabled · Rankings and provider statistics unobserved."
        )
        return
    if detail is None:
        st.caption("Unobserved · No stored rankings or provider statistics.")
        return
    if detail.hits:
        st.markdown("**Retrieval ranking**")
        st.caption(
            "Dense search in returned order. Lower cosine distance means closer "
            "vectors. Relevance is unassessed."
        )
        st.table(
            [
                {
                    "Rank": hit.rank,
                    "Cosine distance": (
                        f"{hit.cosine_distance:.8g}"
                        if hit.cosine_distance
                        else measured(hit.cosine_distance)
                    ),
                    "Chunk reference": measured(hit.chunk_ref),
                }
                for hit in detail.hits
            ]
        )
    elif entry.documents == 0:
        st.caption("Retrieval returned no documents.")
    else:
        st.caption("Retrieval ranks unobserved.")
    if entry.generation_outcome is None:
        st.caption("Unobserved · No generation stage recorded for this attempt.")
        return
    st.markdown("**Ollama response**")
    if not detail.model_dump(exclude={"hits"}, exclude_none=True):
        st.caption("Unobserved · No provider statistics recorded.")
        return
    metrics(
        ("Reported model", measured(detail.model)),
        ("Prompt tokens", measured(detail.prompt_eval_count)),
        ("Output tokens", measured(detail.eval_count)),
    )
    st.table(
        [
            {"Provider stage": label, "Duration": elapsed(ns)}
            for label, ns in (
                ("Model load", detail.load_duration),
                ("Prompt evaluation", detail.prompt_eval_duration),
                ("Output generation", detail.eval_duration),
                ("Provider total", detail.total_duration),
            )
        ]
    )
    st.caption(
        "Provider durations are in milliseconds. Worker elapsed times include "
        "client and network waits. Do not add the two. A model name cannot "
        "verify weights."
    )


def timeline(item, enabled):
    st.markdown("#### Attempt timeline")
    if item.timeline is None:
        st.caption("History read disabled · Prior stages and timings are unobserved.")
        return
    if not item.timeline:
        st.caption("No recorded attempts · No historical stages inferred.")
        return
    if len(item.timeline) < item.attempts:
        st.caption(
            "Partial history · Only the latest 10 recorded claims are requested."
        )
    for entry in item.timeline:
        with st.container(border=True):
            st.markdown(f"##### Attempt {entry.attempt} · {entry.outcome}")
            st.caption(f"Claimed · {stamp(entry.claimed_at)}")
            if entry.finished_at is None:
                st.caption("No finalization or stage measurements were saved.")
                continue
            st.caption(f"Finalized · {stamp(entry.finished_at)}")
            if entry.error:
                st.write("Failure category", entry.error)
            if entry.retry_at:
                st.caption(f"Retry scheduled for · {stamp(entry.retry_at)}")
            st.markdown("**Worker stages**")
            st.table(
                [
                    {
                        "Stage": name,
                        "Outcome": status or "Unobserved",
                        "Elapsed": elapsed(duration),
                    }
                    for name, status, duration in (
                        ("Context", entry.context_outcome, None),
                        ("Retrieval", entry.retrieval_outcome, entry.retrieval_ns),
                        (
                            "LLM generation",
                            entry.generation_outcome,
                            entry.generation_ns,
                        ),
                    )
                ]
            )
            st.caption(
                "Context records status only. Retrieval includes query embedding."
            )
            if entry.documents is not None:
                st.write("Documents returned", entry.documents)
            attempt_details(entry, enabled)


def alert_details(item, enabled):
    label = state_label(item.state)
    event = item.event_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    with st.expander(f"{label} · {event} · {item.reference}"):
        st.write(OUTCOMES[item.state])
        st.markdown(f"**Enrichment attempts (claims)** · {item.attempts}")
        dates = [("Source event", item.event_at), ("Alert recorded", item.recorded_at)]
        for name, value in (
            ("Lease deadline", item.lease_expires_at),
            ("Next retry due", item.next_retry_at),
            ("Enrichment saved", item.enriched_at),
        ):
            if value is not None:
                dates.append((name, value))
        st.table([{"Milestone": k, "Timestamp": stamp(v)} for k, v in dates])
        if item.error:
            st.write("Last stored error category", item.error)
        timeline(item, enabled)
        if item.state == "COMPLETED":
            st.caption(
                "Unassessed · No compatible reference or rubric for this advice. "
                "Completion confirms storage only."
            )


def explorer():
    st.subheader("Tracked alerts")
    st.caption(
        "Live database snapshot · Expand an alert for its saved attempts. "
        "Legacy alerts appear only in Overview. Unobserved means no measurement "
        "was recorded or read."
    )
    if not operations.enabled():
        st.info("Disabled · See docs/operations.md to enable local snapshots.")
        return
    with st.form("explorer", clear_on_submit=True):
        page = st.number_input("Page", min_value=1, max_value=2**31, step=1)
        phrase = st.text_input(
            "Temporary Operations phrase", type="password", max_chars=128
        )
        submitted = st.form_submit_button("Read tracked alerts", type="primary")
    if not submitted:
        st.caption("Unobserved · Submit for a fresh read. Newest records first.")
        return
    try:
        result = operations.executions(phrase, page)
    except operations.SnapshotError as error:
        st.error(str(error))
        return
    st.success(f"Live snapshot · Page {page} · {stamp(result.observed_at)}")
    if result.scripted:
        st.info(
            "Synthetic rehearsal · Retrieval and LLM calls use scripted test doubles."
        )
    elif result.verified_ollama:
        st.info(
            "Synthetic case · Observed LAN Ollama calls with nomic-embed-text "
            "and llama3.2. Elapsed times include network and client work. "
            "Retrieval and answer-quality scores are unobserved."
        )
    if not result.items:
        st.info("No tracked alerts on this page.")
        return
    st.caption("Opaque references stay stable until the Operations API restarts.")
    for item in result.items:
        alert_details(item, result.detail_reads)
    if result.has_more:
        st.caption(f"More alerts available. Request page {page + 1} above.")


def case_explorer():
    # Fixed, content-free projection. Never load arbitrary reports or import test code.
    source = Path(__file__).resolve().parents[1] / "phase14.json"
    try:
        report = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st.warning("Unavailable · Could not read the historical case report.")
        return
    st.divider()
    st.subheader("Candidate case review")
    case_id = st.selectbox("Synthetic case", list(report["cases"]))
    case = report["cases"][case_id]
    expected = "complete" if case["required"] else "correct abstention"
    st.write(f"{case['category'].title()} · Expected {expected}")
    ranking = case["ranking"]
    order = "Unobserved" if ranking is None else " → ".join(ranking) or "Empty"
    st.write("Retrieval order", order)
    scores = case["retrieval"]
    if scores is not None:
        st.table(
            [
                {
                    "Recall@1": scores["recall@1"],
                    "Recall@3": scores["recall@3"],
                    "Reciprocal rank": scores["mrr@3"],
                }
            ]
        )
        st.caption(
            "Recall measures the share of labeled evidence found in the first "
            "one or three results. Reciprocal rank rewards the first relevant hit."
        )
    elif ranking is not None:
        st.caption("Ranking only · No relevant documents labeled for this question.")
    else:
        st.caption("Unobserved · No ranking available.")
    st.write(" · ".join(f"{k.title()} {v.lower()}" for k, v in case["stages"].items()))
    st.write("Outcome", case["status"].replace("_", " "))
    if case["verdict"] is None:
        st.caption("Unassessed · Operational failure excluded from answer scoring.")
    else:
        st.write("Synthetic case verdict", case["verdict"])
        if case["required"]:
            st.write(f"Required spans covered · {case['covered']}/{case['required']}")
        if case["verified"]:
            st.write(f"Relevant citations · {case['relevant']}/{case['verified']}")
        else:
            st.caption("No verified citations · Precision undefined.")
    if case["causes"]:
        st.write("Attribution", ", ".join(x.replace("_", " ") for x in case["causes"]))
    st.caption(
        "Frozen extractive evidence and abstention rules apply only to this "
        "synthetic experiment. No clinical response is linked or graded."
    )
    with st.expander("Experiment identity"):
        st.text(f"Candidate {report['run_id']}\nReference {report['reference_id']}")
        st.json(report["identity"])


def historical():
    st.caption(
        "Historical results · Fixed synthetic experiments. Changing the selection "
        "makes no live calls and does not assess a tracked alert."
    )
    report = st.selectbox(
        "Recorded experiment",
        [
            "Scripted evaluation",
            "Hybrid retrieval",
            "Public FAQ cache",
            "Kafka restart",
        ],
    )
    if report == "Scripted evaluation":
        st.subheader("Scripted evaluation · joint success")
        st.caption(
            "Success requires full retrieval and a complete answer on supported "
            "cases, or correct abstention on unsupported cases."
        )
        st.progress(15 / 16, text="Reference · 15 of 16 paired cases (93.75%)")
        st.progress(8 / 16, text="Candidate · 8 of 16 paired cases (50%)")
        st.markdown("**Candidate results**")
        metrics(
            ("Complete answers", "6/13"),
            ("Relevant citations", "8/11"),
            ("Correct abstentions", "2/3"),
        )
        st.write(
            "Of 18 cases, Q9 timed out during generation and Q11 failed during "
            "retrieval by design. The remaining 16 include 13 supported and 3 "
            "unsupported cases. Citation precision uses 11 verified citations."
        )
        case_explorer()
        st.caption("Source · docs/PROJECT_STATE.md · Phase 14.3 local verification")
    elif report == "Hybrid retrieval":
        st.subheader("Recall@3 · Primary questions Q7–Q15")
        st.progress(1.0, text="Dense · 100%")
        st.progress(1.0, text="Hybrid · 100%")
        st.progress(1 / 3, text="Lexical · 33.3%")
        st.write(
            "Mean share of labeled evidence in the first three hits. "
            "Dense and hybrid rankings tied across all 18 synthetic questions. "
            "Retrieval scores measure labeled matches, independent of answer quality."
        )
        st.caption("Source · docs/knowledge-registry.md · Phase 10.5B2")
    elif report == "Public FAQ cache":
        st.subheader("Public FAQ cache · 8 requests per approach")
        st.table(
            [
                {"Approach": "Direct", "Generation calls": 8, "Median (ms)": 766.2},
                {"Approach": "Cache", "Generation calls": 4, "Median (ms)": 413.6},
            ]
        )
        metrics(("Exact hits", 4), ("Semantic hits", 0), ("Misses", 4))
        st.write("All 16 outputs were valid. Only exact matches avoided generation.")
        st.caption("Source · docs/cache-verification.md · Revised controlled results")
    else:
        st.subheader("Graceful ingestion restart · 100 inputs")
        metrics(("Pending alerts", 40), ("Rejections", 10), ("Final lag", 0))
        st.table(
            [
                {
                    "Checkpoint": label,
                    "Committed": committed,
                    "End": end,
                    "Lag": end - committed,
                }
                for label, committed, end in (
                    ("First batch drained", 50, 50),
                    ("Second batch queued while stopped", 50, 100),
                    ("Restarted and drained", 100, 100),
                )
            ]
        )
        st.write(
            "6.121610 seconds from the ingestion start request to observed commit 100. "
            "This single run measured graceful recovery with enrichment disabled."
        )
        st.caption("Source · docs/compose-demo.md · Controlled restart results")


if view == "Overview":
    overview()
elif view == "Alert explorer":
    explorer()
else:
    historical()
