"""Offline ASGI, aggregate SQL and Streamlit coverage with synthetic data."""

import asyncio
import json
import secrets
import sqlite3
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql
from streamlit.testing.v1 import AppTest

from app.dashboard import operations
from app.operations import ORIGIN, PATH, STATES, operator_key
from tests.unit import test_api_lifecycle as lifecycle

api = lifecycle.api
isolated_app = lifecycle.isolated_app

COUNTS = dict.fromkeys(STATES, 0) | dict(pending=110, retry_pending=3, failed=2)
ROW = dict(COUNTS, attempts=10, rejections=5)
DATA = dict(ROW, observed_at="2026-01-01T00:00:00Z")


def test_gate_and_aggregate(api, caplog):
    from app.backend.operations import enable_overview

    phrase = secrets.token_hex(20)
    header = ("authorization", "Bearer " + operator_key(phrase))

    async def run():
        api.app.state.session_factory = api.main.AsyncSessionLocal
        async with AsyncClient(
            transport=ASGITransport(app=api.app), base_url=ORIGIN
        ) as client:
            assert (await client.get(PATH)).status_code == 404
            with pytest.raises(ValueError):
                enable_overview(api.app, "short")
            enable_overview(api.app, phrase)
            for headers in ([], [("authorization", "Bearer wrong")], [header, header]):
                response = await client.get(PATH, headers=headers)
                assert response.status_code == 403 and not response.content
                assert response.headers["cache-control"] == "no-store"
            assert (
                await client.get(PATH + "?x=1", headers=[header])
            ).status_code == 403
            api.session.execute.assert_not_awaited()

            result = api.session.execute.return_value.mappings().one
            result.return_value = dict(ROW, total=115)
            response = await client.get(PATH, headers=[header])
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            body = response.json()
            assert body.pop("observed_at").endswith("Z")
            assert body == ROW
            api.session.execute.assert_awaited_once()
            statement = api.session.execute.await_args.args[0]
            sql = str(statement.compile(dialect=postgresql.dialect()))
            for field in ("patient", "heart_rate", "ai_advice", "payload", "event_id"):
                assert field not in sql
            assert "LIMIT" not in sql
            check_sql(statement)

            result.return_value = dict(ROW, total=116)
            assert (await client.get(PATH, headers=[header])).status_code == 503
            api.session.execute.side_effect = RuntimeError("PRIVATE")
            response = await client.get(PATH, headers=[header])
            assert response.status_code == 503 and not response.content

    asyncio.run(run())
    for private in (phrase, header[1], "PRIVATE"):
        assert private not in caplog.text


def check_sql(statement):
    # Exercise the aggregate itself, independent of the ASGI result double.
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE synthetic(enrichment_status, enrichment_attempts)")
        db.execute("CREATE TABLE ingestion_rejections(id)")
        sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
        assert dict(db.execute(sql).fetchone()) == dict.fromkeys([*ROW, "total"], 0)
        db.executemany(
            "INSERT INTO synthetic VALUES (?, ?)",
            [(s.upper(), 1) for s in STATES] + [("PENDING", 0)] * 105,
        )
        db.execute("INSERT INTO ingestion_rejections VALUES (1), (2)")
        assert dict(db.execute(sql).fetchone()) == {
            **dict.fromkeys(STATES, 1),
            "pending": 106,
            "total": 111,
            "attempts": 6,
            "rejections": 2,
        }


@pytest.fixture
def http(monkeypatch):
    monkeypatch.setenv("SENTINEL_OPERATIONS", "1")
    monkeypatch.setenv("SENTINEL_BACKEND_URL", ORIGIN)
    client = Mock()
    monkeypatch.setattr(requests.Session, "send", client)
    return client


def reply(status=200, body=DATA):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


def page():
    return AppTest.from_file(
        "app/dashboard/pages/5_Operations.py", default_timeout=10
    ).run()


@pytest.mark.parametrize("base", [None, "http://api:8000", ORIGIN + "@example.org"])
def test_disabled_or_different_host(http, monkeypatch, base):
    if base:
        monkeypatch.setenv("SENTINEL_BACKEND_URL", base)
    else:
        monkeypatch.delenv("SENTINEL_OPERATIONS")
    ui = page()
    assert "Disabled" in ui.info[0].value and not ui.text_input
    with pytest.raises(operations.SnapshotError):
        operations.snapshot(secrets.token_hex(20))
    http.assert_not_called()


@pytest.mark.parametrize(
    "response, message",
    [
        (reply(403), "denied"),
        (reply(404), "Disabled"),
        (reply(503), "Unavailable"),
        (reply(302), "Unavailable"),
        (reply(200, dict(DATA, patient="PRIVATE")), "Unavailable"),
        (reply(200, dict(DATA, pending=-1)), "Unavailable"),
        (reply(200, dict(DATA, pending=True)), "Unavailable"),
        (requests.Timeout("PRIVATE"), "Unavailable"),
    ],
)
def test_snapshot_failure(http, response, message):
    http.side_effect = [response]
    with pytest.raises(operations.SnapshotError, match=message) as error:
        operations.snapshot(secrets.token_hex(20))
    assert "PRIVATE" not in str(error.value)
    assert http.call_count == 1


def test_refresh_and_empty(http):
    ui = page()
    assert not ui.metric and not ui.exception
    http.assert_not_called()
    empty = dict(DATA, **dict.fromkeys(STATES, 0), attempts=0)
    http.side_effect = [reply(), reply(503), reply(body=empty)]
    phrase = secrets.token_hex(20)

    def submit():
        ui.text_input[0].input(phrase)
        ui.button[0].click().run()
        assert not ui.exception

    submit()
    request = http.call_args.args[0]
    assert request.url == ORIGIN + PATH
    assert request.headers["Authorization"] == "Bearer " + operator_key(phrase)
    assert http.call_args.kwargs["allow_redirects"] is False
    assert not http.call_args.kwargs["proxies"]
    assert [m.value for m in ui.metric] == ["115", "113", "10", "5"]
    assert "Live snapshot" in ui.success[0].value
    submit()
    assert "Unavailable" in ui.error[0].value and not ui.metric and not ui.success
    submit()
    assert "No persisted alerts" in ui.info[0].value
    assert ui.metric[-1].value == "5"


def test_benchmarks_without_network(http):
    ui = page()
    ui.radio[0].set_value("Evaluation & benchmarks").run()
    assert [m.value for m in ui.metric] == ["6/13", "8/11", "2/3"]
    for option, source in zip(
        ui.selectbox[0].options,
        ("PROJECT_STATE", "knowledge-registry", "cache-verification", "compose-demo"),
        strict=True,
    ):
        ui.selectbox[0].select(option).run()
        assert not ui.exception and not ui.text_input
        assert "Historical" in ui.caption[0].value and source in ui.caption[-1].value
    assert [m.value for m in ui.metric] == ["40", "10", "0"]
    http.assert_not_called()


def test_phase14_projection_matches_frozen_scoring_contract():
    from tests.composed_evaluation import run
    from tests.evaluation_contract import CASES, Mode, baseline
    from tests.evaluation_report import summarize

    report = json.loads(Path("app/dashboard/phase14.json").read_text())
    assert report["identity"] == asdict(baseline(Mode.COMPOSED))
    assert list(report["cases"]) == [case.id for case in CASES]
    _, rows = asyncio.run(run())
    for key, row in rows.items():
        stages = row.pop("stages")
        assert report["cases"][key] == {
            **row,
            "stages": {name: span["exit"] for name, span in stages.items()},
            "verdict": stages.get("SCORE", {}).get("verdict"),
        }
    totals = summarize(list(report["cases"].values()))
    assert (totals["joint"], totals["evaluated"]) == (8, 16)
    assert (totals["relevant"], totals["verified"]) == (8, 11)


def test_synthetic_case_drilldown(http):
    ui = page()
    ui.radio[0].set_value("Evaluation & benchmarks").run()
    assert "Historical results" in ui.caption[0].value
    assert "does not assess a tracked alert" in ui.caption[0].value
    assert any("full retrieval" in c.value for c in ui.caption)
    assert len(ui.selectbox[1].options) == 18
    assert ui.table[0].value.iloc[0]["Reciprocal rank"] == 0.5
    assert any("CORRECT" in m.value for m in ui.markdown)
    for key, text in (
        ("Q9", "Unassessed"),
        ("Q11", "Unobserved"),
        ("Q17", "Ranking only"),
    ):
        ui.selectbox[1].select(key).run()
        assert not ui.exception and any(text in c.value for c in ui.caption)
    assert not ui.table and any("INCORRECT" in m.value for m in ui.markdown)
    http.assert_not_called()


def test_home(http):
    ui = AppTest.from_file("app/dashboard/home.py", default_timeout=10).run()
    assert not ui.exception
    http.assert_not_called()


def test_local_launcher(api, monkeypatch):
    from app.backend import operations as host

    run = Mock()
    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setattr(host.getpass, "getpass", lambda prompt: secrets.token_hex(20))
    host.main()
    run.assert_called_once_with(
        api.app, host="127.0.0.1", port=8000, proxy_headers=False, access_log=False
    )
    assert PATH not in api.app.openapi()["paths"]
    api.session.execute.assert_not_awaited()
