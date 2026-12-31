"""Exercise dashboard page scripts with synthetic HTTP responses only."""

from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from streamlit.testing.v1 import AppTest

STAMP = "2026-01-01T00:00:00Z"
PATIENT = dict(id="p", full_name="Synthetic", created_at=STAMP, updated_at=STAMP)
HISTORY = dict(id=1, patient_id="p", updated_at=STAMP, notes="old")
ALERT = dict(
    id=1,
    patient_id="p",
    timestamp=STAMP,
    status="CRITICAL",
    heart_rate=135,
    enrichment_status="PENDING",
)


def response(status, body=None):
    result = Mock(status_code=status)
    result.json.return_value = body
    return result


@pytest.fixture
def http(monkeypatch):
    monkeypatch.delenv("SENTINEL_BACKEND_URL", raising=False)
    request = Mock()
    monkeypatch.setattr(requests, "request", request)
    return request


def page(number):
    path = next(Path("app/dashboard/pages").glob(f"{number}_*.py"))
    app = AppTest.from_file(str(path), default_timeout=10).run()
    assert not app.exception
    return app


@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_unreachable_is_not_empty(number, http):
    http.side_effect = requests.Timeout("PRIVATE")
    app = page(number)
    assert "unreachable" in app.error[0].value
    assert "PRIVATE" not in app.error[0].value
    assert not app.warning and not app.info
    assert http.call_args.args == ("GET", "http://127.0.0.1:8000/patients")


def test_live_feed(http, monkeypatch):
    monkeypatch.setenv("SENTINEL_BACKEND_URL", "http://api:8000/")
    http.side_effect = [response(200, [PATIENT]), response(200, [ALERT])]
    app = page(1)
    assert "pending" in app.warning[0].value
    assert http.call_args.args == ("GET", "http://api:8000/history")
    assert http.call_args.kwargs["params"] == {"limit": 20}
    assert http.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize(
    "result",
    [
        response(503, "PRIVATE"),
        response(404, {}),
        response(200, {}),
        response(200, dict(HISTORY, patient_id="other")),
        requests.Timeout("PRIVATE"),
    ],
)
def test_history_unconfirmed_disables_editing(http, result):
    http.side_effect = [response(200, [PATIENT]), result]
    app = page(2)
    assert not app.text_area
    assert "History unavailable" in app.error[0].value
    assert "PRIVATE" not in app.error[0].value


def test_confirmed_absence_enables_creation(http):
    http.side_effect = [
        response(200, [PATIENT]),
        response(404, {"detail": "No medical history found for patient 'p'."}),
    ]
    app = page(2)
    assert len(app.text_area) == 6 and not app.error


def test_history_form_clear(http):
    http.side_effect = [response(200, [PATIENT]), response(200, HISTORY)] * 2 + [
        response(201, dict(HISTORY, notes=None))
    ]
    app = page(2)
    assert app.text_area[-1].value == "old"
    app.text_area[-1].set_value("")
    app.button[1].click().run()
    assert not app.exception and app.success
    assert http.call_args.args[0] == "POST"
    assert http.call_args.kwargs["json"] == {"notes": None}


def test_history_empty_then_failed(http):
    http.side_effect = [
        response(200, [PATIENT]),
        response(200, [PATIENT]),
        response(200, []),
        response(200, [PATIENT]),
        response(503),
    ]
    app = page(3)
    app.button[0].click().run()
    assert "No alerts" in app.info[0].value
    app.button[0].click().run()
    assert app.error and not app.info and not app.exception
    assert "history_data" not in app.session_state


@pytest.mark.parametrize("status", [204, 500])
def test_reset_rotates_session_and_reports_delete_result(http, status):
    http.side_effect = [
        response(200, [PATIENT]),
        response(200, [PATIENT]),
        response(status),
    ]
    app = page(4)
    previous = app.session_state["chat_session_id"]
    assert http.call_count == 1
    app.button[0].click().run()
    assert not app.exception
    assert http.call_args.args == ("DELETE", f"http://127.0.0.1:8000/chat/{previous}")
    assert app.session_state["chat_session_id"] != previous
    if status == 204:
        assert app.success and not app.warning
    else:
        assert app.warning and not app.success


def test_patient_switch_clears_chat_even_if_delete_times_out(http):
    patients = response(200, [PATIENT, dict(PATIENT, id="q")])
    http.side_effect = [patients, patients, requests.Timeout("PRIVATE")]
    app = page(4)
    app.session_state["chat_messages"] = [{"role": "user", "content": "previous"}]
    app.selectbox[0].select("Synthetic (q)").run()
    assert not app.exception and app.warning
    assert app.session_state["chat_patient_id"] == "q"
    assert app.session_state["chat_messages"] == []
    assert not app.chat_message


def test_empty_patients(http):
    http.return_value = response(200, [])
    app = page(3)
    assert "No patients" in app.warning[0].value
    assert not app.error


def test_history_chart_and_filter(http):
    http.side_effect = [response(200, [PATIENT])] * 2 + [response(200, [ALERT])]
    app = page(3)
    app.button[0].click().run()
    assert not app.exception
    assert app.metric[0].value == "1"
    assert http.call_args.kwargs["params"] == {"patient_id": "p", "limit": 50}
