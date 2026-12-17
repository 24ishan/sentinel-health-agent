"""Synthetic history contract and reader tests without Streamlit or a database."""

import asyncio
import json
import sys
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pandas as pd
import pytest
from pydantic import TypeAdapter, ValidationError

with patch("dotenv.load_dotenv"):
    from app.alert_presentation import display_alert
    from app.backend.mcp_tools.patient_tools import PatientToolkit
    from app.backend.schemas import ClinicalAlertResponse


BASE = {
    "id": 1,
    "patient_id": "synthetic",
    "status": "CRITICAL",
    "heart_rate": 130,
    "timestamp": datetime(2025, 2, 1, 10, 30),
}
STATES = [
    ("LEGACY", "AI advice unavailable"),
    ("PENDING", "AI advice pending"),
    ("PROCESSING", "Generating AI advice"),
    ("RETRY_PENDING", "AI advice temporarily unavailable"),
    ("FAILED", "AI advice unavailable"),
    ("COMPLETED", "AI advice unavailable"),
]


def test_history_response_from_attributes():
    adapter = TypeAdapter(list[ClinicalAlertResponse])
    event = uuid4()
    instant = datetime.fromisoformat("2025-02-01T16:00:00+05:30")
    legacy = SimpleNamespace(
        **BASE, enrichment_status="LEGACY", ai_advice="Stored advice"
    )
    pending = SimpleNamespace(
        **(BASE | {"id": 2, "patient_id": None, "timestamp": instant}),
        enrichment_status="PENDING",
        event_id=event,
        event_timestamp=instant,
        ai_advice=None,
        lease_token=uuid4(),
        lease_expires_at=instant,
        next_retry_at=instant,
        enrichment_attempts=2,
        last_error_code="TEST",
    )
    validated = adapter.validate_python([pending, legacy])
    first, second = json.loads(adapter.dump_json(validated))
    assert first == {
        **BASE,
        "id": 2,
        "patient_id": None,
        "timestamp": instant.isoformat(),
        "event_id": str(event),
        "event_timestamp": instant.isoformat(),
        "enrichment_status": "PENDING",
        "ai_advice": None,
        "enriched_at": None,
    }
    assert second == {
        **BASE,
        "timestamp": BASE["timestamp"].isoformat(),
        "ai_advice": "Stored advice",
        "enrichment_status": "LEGACY",
        "event_id": None,
        "event_timestamp": None,
        "enriched_at": None,
    }


@pytest.mark.parametrize("state, fallback", STATES)
def test_missing_advice_preserves_severity(state, fallback):
    response = ClinicalAlertResponse(**BASE, enrichment_status=state, ai_advice=None)
    data = response.model_dump(mode="json")
    assert data["ai_advice"] is None
    display = display_alert(data)
    assert display["status"] == "CRITICAL"
    assert display["enrichment_status"] == state
    assert display["ai_advice"] == fallback


def test_completed_advice_and_completion_time():
    instant = datetime.fromisoformat("2025-02-01T12:00:00+01:00")
    response = ClinicalAlertResponse(
        **BASE,
        enrichment_status="COMPLETED",
        event_id=uuid4(),
        event_timestamp=instant,
        ai_advice="Stored advice",
        enriched_at=instant,
    )
    data = response.model_dump(mode="json")
    assert data["enriched_at"] == instant.isoformat()
    assert display_alert(data)["ai_advice"] == "Stored advice"


def test_api_rejects_unknown_state_but_dashboard_is_defensive():
    with pytest.raises(ValidationError):
        ClinicalAlertResponse(**BASE, enrichment_status="UNEXPECTED")
    display = display_alert(dict(BASE, enrichment_status="UNEXPECTED"))
    assert display["enrichment_status"] == "UNKNOWN"
    assert display["ai_advice"] == "AI advice unavailable"


@pytest.mark.parametrize(
    "missing", ["", "  ", "\t\n", pd.NA, pd.NaT, float("nan"), "None", "NaN", "<NA>"]
)
def test_dashboard_missing_advice(missing):
    alert = dict(BASE, ai_advice=missing, enrichment_status="PROCESSING")
    assert display_alert(alert)["ai_advice"] == "Generating AI advice"


def test_mixed_dashboard_frame():
    alerts = [
        dict(BASE, ai_advice="Historical advice"),
        dict(BASE, enrichment_status=pd.NA),
        dict(BASE, enrichment_status="PENDING", event_id=uuid4(), lease_token=uuid4()),
    ]
    df = pd.DataFrame(display_alert(alert) for alert in alerts)
    assert list(df) == [
        "timestamp",
        "patient_id",
        "heart_rate",
        "status",
        "enrichment_status",
        "ai_advice",
    ]
    assert df["enrichment_status"].tolist() == ["LEGACY", "LEGACY", "PENDING"]
    assert df["ai_advice"].tolist() == [
        "Historical advice",
        "AI advice unavailable",
        "AI advice pending",
    ]


def test_chatbot_recent_alerts_without_database():
    rows = [
        SimpleNamespace(**BASE, enrichment_status=state, ai_advice=None)
        for state, _ in STATES
    ]
    rows.append(
        SimpleNamespace(
            **BASE, enrichment_status="LEGACY", ai_advice="Historical advice"
        )
    )
    result = Mock()
    result.scalars.return_value.all.return_value = rows
    session = Mock(execute=AsyncMock(return_value=result))
    tables = SimpleNamespace(
        POSTGRES_CLINICAL_ALERTS_TABLE="clinical_alerts",
        POSTGRES_PATIENTS_TABLE="patients",
        POSTGRES_MEDICAL_HISTORY_TABLE="medical_history",
    )
    with patch.dict(sys.modules, {"app.utils.config": tables}):
        context = asyncio.run(
            PatientToolkit(session)._tool_get_recent_alerts("synthetic", limit=7)
        )
    lines = context.splitlines()[1:]
    assert len(lines) == len(rows)
    for line, (state, fallback) in zip(lines[:-1], STATES, strict=True):
        assert "[2025-02-01 10:30] Status: CRITICAL | HR: 130 BPM" in line
        assert f"Enrichment: {state}" in line
        assert fallback in line
        assert "AI Advice:" not in line
    assert "AI Advice: Historical advice" in lines[-1]
