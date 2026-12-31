"""Only synthetic rows and in-process HTTP. No worker or live database."""

import asyncio
import secrets
import sqlite3
from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql

from app.dashboard import operations
from app.operations import ALERTS, ORIGIN, PAGE_SIZE, PATH, operator_key
from tests.unit import test_operations as base

api = base.api
isolated_app = base.isolated_app
http = base.http

STAMP = "2026-01-01T00:00:00Z"
ROW = dict(
    reference="1234567890abcdef",
    state="PENDING",
    event_at=STAMP,
    recorded_at="2026-01-01T00:00:01",
    attempts=0,
    next_retry_at=None,
    lease_expires_at=None,
    enriched_at=None,
    error=None,
)


def payload(*items, more=False):
    return dict(observed_at=STAMP, items=list(items), has_more=more)


def test_protected_explorer_and_shared_boundary(api):
    from app.backend.operations import enable_overview

    phrase = secrets.token_hex(20)
    header = ("Authorization", "Bearer " + operator_key(phrase))
    path = ALERTS + "/1"

    async def run():
        api.app.state.session_factory = api.main.AsyncSessionLocal
        async with AsyncClient(
            transport=ASGITransport(app=api.app), base_url=ORIGIN
        ) as client:
            assert (await client.get(path)).status_code == 404
            enable_overview(api.app, phrase)
            for endpoint in (PATH, path):
                for headers in ([], [("Authorization", "wrong")], [header, header]):
                    result = await client.get(endpoint, headers=headers)
                    assert result.status_code == 403 and not result.content
                    assert result.headers["cache-control"] == "no-store"
                denied = await client.get(endpoint + "?page=2", headers=[header])
                assert denied.status_code == 403
            for page in ("0", "1.1", "2147483649", "PRIVATE", "-1"):
                result = await client.get(ALERTS + "/" + page, headers=[header])
                assert result.status_code == 400 and not result.content
            api.session.execute.assert_not_awaited()

            mappings = api.session.execute.return_value.mappings.return_value
            mappings.one.return_value = dict(base.ROW, total=115)
            assert (await client.get(PATH, headers=[header])).status_code == 200
            source = dict(ROW, id=987654, event_at=datetime.fromisoformat(STAMP))
            source.update(recorded_at=None, state="FAILED", attempts=1)
            del source["reference"], source["error"]
            mappings.all.return_value = [
                dict(source, id=i, last_error_code=code)
                for i, code in enumerate(
                    ["PRIVATE", "PATIENT_MISSING", "TIMEOUT"] + [None] * 8, 987654
                )
            ]
            result = await client.get(path, headers=[header])
            assert result.status_code == 200
            assert result.headers["cache-control"] == "no-store"
            data = result.json()
            items = data["items"]
            assert data["has_more"] and len(items) == PAGE_SIZE
            assert len({item["reference"] for item in items}) == PAGE_SIZE
            assert set(items[0]) == set(ROW)
            assert [item["error"] for item in items[:3]] == [
                "OTHER",
                "CONTEXT_UNAVAILABLE",
                "TIMEOUT",
            ]
            assert "PRIVATE" not in result.text and "PATIENT" not in result.text
            again = await client.get(path, headers=[header])
            assert again.json()["items"] == items
            await client.get(ALERTS + "/2", headers=[header])
            statements = api.session.execute.await_args_list
            check_pages(statements[-2].args[0], statements[-1].args[0])
            api.session.execute.side_effect = RuntimeError("PRIVATE")
            failed = await client.get(path, headers=[header])
            assert failed.status_code == 503 and not failed.content

    asyncio.run(run())


def check_pages(first, second):
    sql = str(first.compile(dialect=postgresql.dialect()))
    for private in ("patient", "heart_rate", "ai_advice", "event_id", "lease_token"):
        assert private not in sql
    assert "LIMIT" in sql and "OFFSET" in sql
    with sqlite3.connect(":memory:") as db:
        db.execute(
            """CREATE TABLE synthetic(id, enrichment_status, event_timestamp,
            timestamp, enrichment_attempts, next_retry_at, lease_expires_at,
            enriched_at, last_error_code)"""
        )
        db.executemany(
            "INSERT INTO synthetic(id, enrichment_status) VALUES (?, ?)",
            [(i, "PENDING") for i in range(12)] + [(13, "LEGACY")],
        )

        def ids(query):
            text = str(query.compile(compile_kwargs={"literal_binds": True}))
            return [r[0] for r in db.execute(text)]

        assert ids(first) == list(range(11, 0, -1))  # Includes one lookahead.
        assert ids(second) == [1, 0]


@pytest.mark.parametrize(
    "bad",
    [
        dict(state="LEGACY"),
        dict(event_at="2026-01-01T00:00:00"),
        dict(state="PROCESSING"),
        dict(state="RETRY_PENDING"),
        dict(state="COMPLETED"),
        dict(enriched_at=STAMP),
        dict(patient_id="PRIVATE"),
        dict(reference="PRIVATE"),
        dict(error="PRIVATE"),
        dict(attempts=-1),
    ],
)
def test_reject_untrusted_data(http, bad):
    http.return_value = base.reply(body=payload(ROW | bad))
    with pytest.raises(operations.SnapshotError, match="Unavailable"):
        operations.executions(secrets.token_hex(20), 1)


def test_explorer_ui_and_denied_refresh(http):
    ui = base.page()
    ui.radio[0].set_value("Alert explorer").run()
    assert not ui.exception and not ui.expander
    http.assert_not_called()
    later = "2026-01-01T00:05:00+00:00"
    rows = [
        ROW.copy(),
        dict(ROW, state="PROCESSING", attempts=2, lease_expires_at=later),
        dict(
            ROW, state="RETRY_PENDING", attempts=1, next_retry_at=later, error="TIMEOUT"
        ),
        dict(ROW, state="FAILED", attempts=3, error="ATTEMPTS_EXHAUSTED"),
        dict(ROW, state="COMPLETED", attempts=1, enriched_at=later),
    ]
    for i, row in enumerate(rows):
        row["reference"] = f"{i:016x}"
    http.side_effect = [
        base.reply(body=payload(*rows, more=True)),
        base.reply(403),
        base.reply(503),
        base.reply(body=payload()),
    ]

    def submit():
        ui.text_input[0].input(secrets.token_hex(20))
        ui.button[0].click().run()
        assert not ui.exception

    ui.number_input[0].set_value(2)
    submit()
    request = http.call_args.args[0]
    assert request.url == ORIGIN + ALERTS + "/2"
    assert not http.call_args.kwargs["allow_redirects"]
    assert not http.call_args.kwargs["proxies"]
    assert len(ui.expander) == 5
    assert "page 3" in ui.caption[-1].value
    assert "zone unspecified" in ui.table[0].value.iloc[1]["Timestamp"]
    assert ui.table[1].value.iloc[-1]["Milestone"] == "Lease deadline"
    assert ui.table[2].value.iloc[-1]["Milestone"] == "Next retry due"
    assert ui.table[4].value.iloc[-1]["Milestone"] == "Enrichment saved"
    assert any("TIMEOUT" in m.value for m in ui.markdown)
    assert any("Unobserved" in m.value for m in ui.caption)
    for message in ("Access denied", "Unavailable"):
        submit()
        assert message in ui.error[0].value
        assert not ui.expander and not ui.table and not ui.success
    submit()
    assert "No tracked alerts" in ui.info[0].value and not ui.expander


def test_explorer_disabled(http, monkeypatch):
    monkeypatch.delenv("SENTINEL_OPERATIONS")
    ui = base.page()
    ui.radio[0].set_value("Alert explorer").run()
    assert "Disabled" in ui.info[0].value and not ui.text_input
    http.assert_not_called()
