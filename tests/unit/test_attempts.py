"""Offline checks of the optional attempt writer, stage measurements and reader."""

import asyncio
import json
import secrets
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects.postgresql.asyncpg import dialect
from sqlalchemy.exc import SQLAlchemyError

from app.backend import enrichment_worker as entry
from app.backend.services import alert_enrichment as generation
from app.backend.services.attempts import (
    ATTEMPTS,
    DETAILS,
    HITS,
    USAGE_FIELDS,
    Measurements,
)
from app.backend.services.enrichment_store import ErrorCode, Finalization, StoreFailure
from app.backend.services.enrichment_worker import EnrichmentWorker, WorkerSettings
from app.operations import ALERTS, ORIGIN, Attempt, AttemptDetails, operator_key
from tests.unit import test_alert_explorer as explorer
from tests.unit import test_alert_generation as gen
from tests.unit import test_enrichment_store as storage
from tests.unit import test_operations as ops

factory = storage.factory
store = storage.store
http = ops.http


def compiled(statement):
    return statement.compile(dialect=dialect())


def test_additive_contract():
    sql = Path("migrations/007_alert_enrichment_attempts.sql").read_text()
    assert sql.count("CREATE TABLE") == 1 and sql.rstrip().endswith("COMMIT;")
    assert "PRIMARY KEY (alert_id, attempt)" in sql
    assert "REFERENCES public.clinical_alerts(id)" in sql
    assert set(ATTEMPTS.c.keys()) == (set(Attempt.model_fields) - {"details"}) | {
        "alert_id"
    }
    for column in ATTEMPTS.c:
        assert f"    {column.name} " in sql
    for unsafe in ("patient", "lease_token", "advice text", "prompt", "ALTER TABLE"):
        assert unsafe not in sql


def test_missing_schema_aborts_before_models(factory, caplog):
    engine = Mock(dispose=AsyncMock())
    rag = Mock()
    probe = factory.return_value.__aenter__.return_value
    probe.execute = AsyncMock(side_effect=SQLAlchemyError("PRIVATE"))
    with pytest.raises(entry.WorkerError):
        asyncio.run(
            entry.run_worker(
                asyncio.Event(),
                WorkerSettings(),
                database_factory=lambda: (factory, engine),
                rag_factory=rag,
                trace_attempts=True,
            )
        )
    assert "alert_enrichment_attempts" in str(probe.execute.await_args.args[0])
    engine.dispose.assert_awaited_once()
    rag.assert_not_called()
    factory.begin.assert_not_called()
    assert "PRIVATE" not in caplog.text


@pytest.fixture
def traced(factory, store):
    factory.return_value.__aenter__.return_value.execute = AsyncMock()
    asyncio.run(store.enable_tracing())
    session = factory.begin.return_value.__aenter__.return_value
    session.scalar.side_effect = [1, 1]
    return store, session


def generator():
    backend = Mock(
        retrieve_guidelines=AsyncMock(
            return_value=[generation.Document(page_content=gen.GUIDELINE)]
        ),
        generate_once=AsyncMock(return_value=gen.ADVICE),
    )
    service = generation.AlertEnrichment(None, backend)
    service._load_context = AsyncMock(
        return_value=generation._PatientContext(*(["PRIVATE"] * 7))
    )
    return service, backend


@pytest.mark.parametrize(
    "mode,state,retrieval,count,model,error",
    [
        ("ok", "COMPLETED", "OK", 1, "OK", None),
        ("missing", "FAILED", None, None, None, "CONTEXT_UNAVAILABLE"),
        ("empty", "RETRY_PENDING", "EMPTY", 0, None, "RETRIEVAL_FAILED"),
        ("search", "RETRY_PENDING", "FAILED", None, None, "RETRIEVAL_FAILED"),
        ("timeout", "RETRY_PENDING", "OK", 1, "TIMEOUT", "TIMEOUT"),
        ("invalid", "FAILED", "OK", 1, "INVALID", "INVALID_ADVICE"),
        ("model", "RETRY_PENDING", "OK", 1, "FAILED", "INFERENCE_FAILED"),
    ],
)
def test_worker_transaction(
    traced, factory, mode, state, retrieval, count, model, error
):
    store, session = traced
    job = asyncio.run(store.claim())
    insert = compiled(session.scalar.await_args.args[0])
    assert "INSERT INTO public.alert_enrichment_attempts" in str(insert)
    assert insert.params == {"alert_id": 1, "attempt": 1}
    service, backend = generator()
    if mode == "missing":
        service._load_context.return_value = None
    if mode == "empty":
        backend.retrieve_guidelines.return_value = []
    if mode == "search":
        backend.retrieve_guidelines.side_effect = RuntimeError("PRIVATE")
    if mode == "timeout":
        backend.generate_once.side_effect = TimeoutError("PRIVATE")
    if mode == "invalid":
        backend.generate_once.return_value = " "
    if mode == "model":
        backend.generate_once.side_effect = ValueError("PRIVATE")
    session.scalar.side_effect = [1, state, 1]
    worker = EnrichmentWorker(store, service, WorkerSettings())
    with patch.object(generation, "monotonic_ns", side_effect=[0, 10, 22, 30, 90]):
        outcome = asyncio.run(worker._process(job))
    assert outcome.value == state
    assert factory.begin.call_count == 2
    lock, update, trace = [
        compiled(call.args[0]) for call in session.scalar.await_args_list[-3:]
    ]
    assert "FOR UPDATE" in str(lock)
    assert "lease_expires_at > clock_timestamp()" in str(update)
    assert "FROM public.clinical_alerts" in str(trace)
    assert "retry_at=public.clinical_alerts.next_retry_at" in str(trace)
    assert "lease_token" not in str(trace)
    data = trace.params
    assert data["retrieval_ns"] == (12 if retrieval else None)
    assert data["generation_ns"] == (60 if model else None)
    assert data["documents"] == count and data["error"] == error
    assert data["retrieval_outcome"] == retrieval
    assert data["generation_outcome"] == model
    assert data["context_outcome"] == ("FAILED" if mode == "missing" else "OK")
    for forbidden in ("PRIVATE", gen.GUIDELINE, gen.ADVICE, str(job.lease_token)):
        assert forbidden not in repr(data)


@pytest.mark.parametrize("stage", ["insert", "finish", "absent"])
def test_rollback_requested_on_trace_write_failure(traced, factory, stage):
    store, session = traced
    fail = SQLAlchemyError("PRIVATE")
    if stage == "insert":
        session.scalar.side_effect = [1, fail]
        outcome = asyncio.run(store.claim())
    else:
        job = asyncio.run(store.claim())
        session.scalar.side_effect = [1, "FAILED", None if stage == "absent" else fail]
        outcome = asyncio.run(store.fail(job, ErrorCode.PATIENT_MISSING))
    assert outcome is StoreFailure.DB_FAILURE
    assert factory.begin.return_value.__aexit__.await_args.args[0] is SQLAlchemyError


@pytest.mark.parametrize("responses", [[None], [1, None]])
def test_lost_lease_never_finalizes_trace(traced, responses):
    store, session = traced
    job = asyncio.run(store.claim())
    session.scalar.reset_mock()
    session.scalar.side_effect = responses
    assert asyncio.run(store.complete(job, "x")) is Finalization.OWNERSHIP_LOST
    assert session.scalar.await_count == len(responses)
    for call in session.scalar.await_args_list:
        sql = str(compiled(call.args[0]))
        assert "lease_token" in sql
        assert "alert_enrichment_attempts" not in sql


def test_cancel_then_reclaim(traced, factory):
    store, session = traced
    job = asyncio.run(store.claim())
    service, backend = generator()
    backend.generate_once.side_effect = asyncio.CancelledError()
    worker = EnrichmentWorker(store, service, WorkerSettings())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker._process(job))
    assert factory.begin.call_count == 1
    assert job.measurements.generation_ns is None
    result = session.execute.return_value.one
    result.return_value = (*result.return_value[:6], 2, *result.return_value[7:])
    session.scalar.side_effect = [1, 2]
    reclaimed = asyncio.run(store.claim())
    assert reclaimed.measurements is not job.measurements
    interrupt = compiled(session.execute.await_args.args[0])
    assert interrupt.params["outcome"] == "INTERRUPTED"
    assert "finished_at" not in str(interrupt)


def test_outer_model_budget():
    async def slow(*args):
        await asyncio.Event().wait()

    service, backend = generator()
    backend.retrieve_guidelines.side_effect = slow
    store = Mock(retry=AsyncMock(return_value=Finalization.RETRY_PENDING))
    worker = EnrichmentWorker(store, service, WorkerSettings(generation_timeout=0.01))
    job = replace(gen.JOB, measurements=Measurements())
    assert asyncio.run(worker._process(job)) is Finalization.RETRY_PENDING
    assert job.measurements.retrieval_outcome == "TIMEOUT"
    assert job.measurements.retrieval_ns >= 0
    assert job.measurements.generation_ns is None
    assert store.retry.await_args.args[1] is ErrorCode.TIMEOUT


def attempt(**changes):
    return (
        dict.fromkeys(Attempt.model_fields)
        | {"attempt": 1, "claimed_at": explorer.STAMP, "outcome": "INCOMPLETE"}
        | changes
    )


OK = dict(
    context_outcome="OK",
    retrieval_outcome="OK",
    retrieval_ns=1_250_000,
    documents=2,
    generation_outcome="OK",
    generation_ns=0,
    finished_at=explorer.STAMP,
    outcome="COMPLETED",
)


@pytest.mark.parametrize("details", [False, True])
def test_protected_timeline(factory, details):
    from app.backend.operations import enable_overview

    phrase = secrets.token_hex(20)
    header = {"Authorization": "Bearer " + operator_key(phrase)}
    instant = datetime.fromisoformat(explorer.STAMP)
    row = dict(
        id=27,
        state="COMPLETED",
        event_at=instant,
        recorded_at=None,
        attempts=2,
        next_retry_at=None,
        lease_expires_at=None,
        enriched_at=instant,
        last_error_code=None,
    )
    a = attempt(claimed_at=instant, outcome="INTERRUPTED")
    b = attempt(**OK, attempt=2, claimed_at=instant)
    b["finished_at"] = instant

    async def run():
        app = FastAPI()
        app.state.session_factory = factory
        session = factory.return_value.__aenter__.return_value
        session.execute = AsyncMock(return_value=Mock())
        enable_overview(app, phrase, trace_attempts=True, trace_details=details)
        if details:
            a.update(detail_attempt=None)
            b.update(
                dict.fromkeys(USAGE_FIELDS),
                detail_attempt=2,
                model="llama3.2",
                hits=HIT_ROWS,
                eval_count=0,
            )
        path = ALERTS + "/1"
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            assert (await client.get(path)).status_code == 403
            session.execute.assert_not_awaited()
            mappings = session.execute.return_value.mappings
            mappings.return_value = [row | a, row | b]
            response = await client.get(path, headers=header)
            assert response.status_code == 200
            data = response.json()["items"]
            assert len(data) == 1
            assert [t["attempt"] for t in data[0]["timeline"]] == [1, 2]
            query = str(compiled(session.execute.await_args.args[0]))
            assert "LEFT OUTER JOIN LATERAL" in query
            assert query.count("LIMIT") == 2
            assert ("public.alert_attempt_details" in query) == details
            assert ("public.alert_retrieval_hits" in query) == details
            if details:
                assert "ORDER BY public.alert_retrieval_hits.rank" in query
                assert "details" not in data[0]["timeline"][0]
                saved = data[0]["timeline"][1]["details"]
                assert saved["hits"] == HIT_ROWS and saved["eval_count"] == 0
                mappings.return_value = [row | dict(b, model="PRIVATE")]
                denied = await client.get(path, headers=header)
                assert denied.status_code == 503 and not denied.content
            for key in ("alert_id", "event_id", "lease_token", "patient", "advice"):
                assert key not in response.text
            mappings.return_value = [row | dict.fromkeys(Attempt.model_fields)]
            empty = await client.get(path, headers=header)
            assert empty.json()["items"][0]["timeline"] == []
            mappings.return_value = [row | b, row | a]
            assert (await client.get(path, headers=header)).status_code == 503
            session.execute.side_effect = SQLAlchemyError("PRIVATE")
            failed = await client.get(path, headers=header)
            assert failed.status_code == 503 and not failed.content

    asyncio.run(run())


@pytest.mark.parametrize(
    "changes",
    [
        dict(documents=-1),
        dict(documents=0),
        dict(retrieval_ns=None),
        dict(generation_ns=-2),
        dict(outcome="INCOMPLETE"),
        dict(outcome="RETRY_PENDING", error="TIMEOUT"),
        dict(context_outcome="FAILED"),
        dict(error="PRIVATE"),
        dict(prompt="PRIVATE"),
        dict(lease_token="PRIVATE"),
    ],
)
def test_reject_inconsistent_history(changes):
    with pytest.raises(ValueError):
        Attempt.model_validate_json(json.dumps(attempt(**(OK | changes))))


def test_streamlit_timeline_and_failed_refresh(http):
    ui = ops.page()
    ui.radio[0].set_value("Alert explorer").run()
    timeline = [
        attempt(outcome="INTERRUPTED"),
        attempt(
            attempt=2,
            outcome="RETRY_PENDING",
            finished_at=explorer.STAMP,
            retry_at=explorer.STAMP,
            error="RETRIEVAL_FAILED",
            context_outcome="OK",
            retrieval_outcome="EMPTY",
            retrieval_ns=25,
            documents=0,
        ),
        attempt(attempt=3, **OK),
    ]
    record = dict(
        explorer.ROW, attempts=3, state="COMPLETED", enriched_at=explorer.STAMP
    )
    http.side_effect = [
        ops.reply(
            body=explorer.payload(dict(record, timeline=timeline)) | {"scripted": True}
        ),
        ops.reply(403),
        ops.reply(body=explorer.payload(dict(record, timeline=[]))),
    ]

    def submit():
        ui.text_input[0].input(secrets.token_hex(20))
        ui.button[0].click().run()
        assert not ui.exception

    submit()
    assert "scripted test doubles" in ui.info[0].value
    assert len(ui.table) == 3
    assert list(ui.table[1].value["Elapsed"]) == [
        "Unobserved",
        "<0.001 ms",
        "Unobserved",
    ]
    assert list(ui.table[2].value["Elapsed"]) == ["Unobserved", "1.250 ms", "0.000 ms"]
    assert any("Retry scheduled" in c.value for c in ui.caption)
    assert any("INTERRUPTED" in m.value for m in ui.markdown)
    submit()
    assert not ui.table and not ui.expander
    submit()
    assert any("No recorded attempts" in c.value for c in ui.caption)


def test_exhausted_claim_stays_incomplete(traced):
    store, session = traced
    session.scalars.side_effect = [
        Mock(all=Mock(return_value=rows)) for rows in ([], [], [8], [8])
    ]
    assert asyncio.run(store.terminalize_exhausted(limit=1)) == 1
    statement = compiled(session.execute.await_args.args[0])
    assert "INCOMPLETE" in statement.params.values()
    assert statement.params["outcome"] == "INTERRUPTED"
    assert "finished_at" not in str(statement)


def test_disabled_does_not_read_or_write_attempts(factory, store):
    job = asyncio.run(store.claim())
    assert job.measurements is None
    factory.assert_not_called()
    session = factory.begin.return_value.__aenter__.return_value
    session.scalar.side_effect = [1, "COMPLETED"]
    assert asyncio.run(store.complete(job, "synthetic")) is Finalization.COMPLETED
    for method in (session.scalar, session.execute):
        for call in method.await_args_list:
            assert "alert_enrichment_attempts" not in str(compiled(call.args[0]))


@pytest.mark.parametrize("flag", [False, True])
def test_cli_explicit_activation(monkeypatch, flag):
    monkeypatch.setattr("sys.argv", ["worker"] + (["--trace-attempts"] if flag else []))
    with patch.object(entry, "_serve", new_callable=AsyncMock) as run:
        assert entry.main() == 0
        assert run.await_args.kwargs == {"trace_attempts": flag, "trace_details": False}


def test_finalization_uses_persisted_attempt_number(traced):
    store, session = traced
    job = asyncio.run(store.claim())
    session.scalar.side_effect = [1, "FAILED", 1]
    outcome = asyncio.run(
        store.retry(replace(job, attempts=99), ErrorCode.TIMEOUT, storage.LEASE)
    )
    assert outcome is Finalization.FAILED
    commands = [compiled(c.args[0]) for c in session.scalar.await_args_list[-3:]]
    assert all(99 not in q.params.values() for q in commands)
    assert "clinical_alerts.enrichment_attempts =" in str(commands[-1])


HIT_ROWS = [
    dict(rank=1, chunk_ref="a" * 32, cosine_distance=0.0),
    dict(rank=2, chunk_ref=None, cosine_distance=None),
]


def test_008_contract():
    sql = Path("migrations/008_alert_attempt_details.sql").read_text()
    assert sql.count("CREATE TABLE") == 2 and sql.rstrip().endswith("COMMIT;")
    assert "REFERENCES public.alert_enrichment_attempts(alert_id, attempt)" in sql
    assert "REFERENCES public.alert_attempt_details(alert_id, attempt)" in sql
    assert "PRIMARY KEY (alert_id, attempt, rank)" in sql
    for table in (DETAILS, HITS):
        assert f"CREATE TABLE public.{table.name}" in sql
        for col in table.c:
            assert f"    {col.name} " in sql
    assert not any(x in sql for x in ("ALTER ", "DROP ", "UPDATE ", "INSERT "))


def test_detail_opt_in_checks_both_tables_before_models(factory, monkeypatch):
    monkeypatch.setattr("sys.argv", ["worker", "--trace-details"])
    with patch.object(entry, "_serve", new_callable=AsyncMock) as run:
        assert entry.main() == 0
        assert run.await_args.kwargs["trace_details"]
    rag = Mock()
    probe = factory.return_value.__aenter__.return_value
    probe.execute = AsyncMock(side_effect=[None, None, SQLAlchemyError("PRIVATE")])
    with pytest.raises(entry.WorkerError):
        asyncio.run(
            entry.run_worker(
                asyncio.Event(),
                WorkerSettings(),
                database_factory=lambda: (factory, Mock(dispose=AsyncMock())),
                rag_factory=rag,
                trace_details=True,
            )
        )
    rag.assert_not_called()
    factory.begin.assert_not_called()
    assert "public.alert_retrieval_hits" in str(probe.execute.await_args.args[0])


@pytest.mark.parametrize("case", ["ok", "lease", "details", "hits", "partial"])
def test_detail_fence_and_atomic_writes(factory, store, case):
    factory.return_value.__aenter__.return_value.execute = AsyncMock()
    asyncio.run(store.enable_tracing(details=True))
    session = factory.begin.return_value.__aenter__.return_value
    session.scalar.side_effect = [1, 1]
    job = replace(asyncio.run(store.claim()), attempts=99)
    m = job.measurements
    assert m.details.hits == []
    m.documents = 2
    m.context_outcome = m.retrieval_outcome = m.generation_outcome = "OK"
    m.retrieval_ns, m.generation_ns = 1, 2
    m.details = AttemptDetails(hits=HIT_ROWS, eval_count=2)
    fail = SQLAlchemyError("PRIVATE")
    session.scalar.side_effect = [
        1,
        None if case == "lease" else "COMPLETED",
        1,
        fail if case == "details" else 1,
    ]
    session.scalars.reset_mock()
    if case == "hits":
        session.scalars.side_effect = fail
    else:
        session.scalars.return_value = [1] if case == "partial" else [2, 1]
    result = asyncio.run(store.complete(job, "PRIVATE"))
    if case == "lease":
        assert result is Finalization.OWNERSHIP_LOST
        session.scalars.assert_not_awaited()
        return
    written = compiled(session.scalar.await_args.args[0])
    assert written.params["attempt"] == 1 and written.params["eval_count"] == 2
    assert "PRIVATE" not in repr(written.params)
    if case == "ok":
        assert result is Finalization.COMPLETED
        hits = compiled(session.scalars.await_args.args[0])
        assert "INSERT INTO public.alert_retrieval_hits" in str(hits)
        assert "PRIVATE" not in repr(hits.params) and 99 not in hits.params.values()
    else:
        assert result is StoreFailure.DB_FAILURE
        assert (
            factory.begin.return_value.__aexit__.await_args.args[0] is SQLAlchemyError
        )


def test_untrusted_provider_metadata():
    m = Measurements(details=AttemptDetails(hits=[]))
    for packet in (None, {}, {"done": False, "eval_count": 1}, "PRIVATE"):
        m.observe_generation(packet)
    m.observe_generation(
        dict(
            done=True,
            model="PRIVATE",
            eval_count=True,
            total_duration=2**63,
            prompt_eval_count=-1,
            eval_duration=1.2,
            load_duration="20",
            prompt="PRIVATE",
        )
    )
    assert m.details.model_dump(exclude_none=True) == {"hits": []}


@pytest.mark.parametrize(
    "hits",
    [
        HIT_ROWS[::-1],
        HIT_ROWS[:1],
        [dict(HIT_ROWS[0], chunk_ref="PRIVATE"), HIT_ROWS[1]],
        [dict(HIT_ROWS[0], cosine_distance=float("inf")), HIT_ROWS[1]],
    ],
)
def test_malformed_detail_rejected(hits):
    with pytest.raises(ValueError):
        Attempt.model_validate_json(json.dumps(attempt(**OK, details=dict(hits=hits))))


def test_detail_ui(http):
    ui = ops.page()
    ui.radio[0].set_value("Alert explorer").run()
    entry = attempt(
        **OK,
        details=dict(
            hits=HIT_ROWS, model="llama3.2", eval_count=0, total_duration=4000
        ),
    )
    record = dict(
        explorer.ROW,
        attempts=1,
        state="COMPLETED",
        enriched_at=explorer.STAMP,
        timeline=[entry],
    )
    http.return_value = ops.reply(
        body=explorer.payload(record) | {"detail_reads": True}
    )
    ui.text_input[0].input(secrets.token_hex(20))
    ui.button[0].click().run()
    assert not ui.exception
    assert list(ui.table[2].value["Cosine distance"]) == ["0.0", "Unobserved"]
    assert list(ui.table[2].value["Rank"]) == [1, 2]
    assert [(m.label, m.value) for m in ui.metric] == [
        ("Reported model", "llama3.2"),
        ("Prompt tokens", "Unobserved"),
        ("Output tokens", "0"),
    ]
    assert list(ui.table[3].value["Provider stage"]) == [
        "Model load",
        "Prompt evaluation",
        "Output generation",
        "Provider total",
    ]
    assert ui.table[3].value.iloc[-1]["Duration"] == "0.004 ms"
    assert any("Unassessed" in c.value for c in ui.caption)
    http.return_value = ops.reply(403)
    ui.text_input[0].input(secrets.token_hex(20))
    ui.button[0].click().run()
    assert not ui.exception and "denied" in ui.error[0].value
    assert not ui.metric and not ui.table and not ui.expander
