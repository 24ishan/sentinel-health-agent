"""Dashboard HTTP boundary. Only fixed, display-safe errors cross into pages."""

import os
from urllib.parse import quote

import requests
from pydantic import TypeAdapter, ValidationError

from app.backend.schemas import (
    ChatResponse,
    ClinicalAlertResponse,
    MedicalHistoryResponse,
    PatientResponse,
)


class BackendError(Exception):
    pass


def _request(method, path, schema, *, status=200, timeout=5, missing=None, **kwargs):
    base = os.getenv("SENTINEL_BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
    try:
        response = requests.request(
            method, base + path, timeout=timeout, allow_redirects=False, **kwargs
        )
    except requests.RequestException:
        raise BackendError(
            "Service unreachable. Check the backend and retry."
        ) from None

    try:
        if (
            missing
            and response.status_code == 404
            and response.json() == {"detail": missing}
        ):
            return None
        if response.status_code != status:
            if response.status_code == 422:
                raise BackendError("Invalid input. Check the form fields.")
            if response.status_code >= 500:
                raise BackendError("Service unavailable. Try again later.")
            raise BackendError("The backend did not accept the request.")
        if status == 204:
            return None
        adapter = TypeAdapter(schema)
        return adapter.dump_python(
            adapter.validate_python(response.json()), mode="json"
        )
    except (ValidationError, ValueError):
        raise BackendError("Unexpected backend response.") from None


def patients():
    return _request("GET", "/patients", list[PatientResponse])


def register(payload):
    return _request(
        "POST", "/patients", PatientResponse, status=201, timeout=10, json=payload
    )


def alerts(limit, patient_id=None):
    params = {"limit": limit}
    if patient_id:
        params["patient_id"] = patient_id
    rows = _request("GET", "/history", list[ClinicalAlertResponse], params=params)
    if patient_id and any(row["patient_id"] != patient_id for row in rows):
        raise BackendError("Unexpected patient in alert history.")
    return rows


def medical_history(patient_id, payload=None):
    path = f"/patients/{quote(patient_id, safe='')}/history"
    if payload is None:
        row = _request(
            "GET",
            path,
            MedicalHistoryResponse,
            missing=f"No medical history found for patient '{patient_id}'.",
        )
    else:
        row = _request(
            "POST", path, MedicalHistoryResponse, status=201, timeout=10, json=payload
        )
    if row is not None and row["patient_id"] != patient_id:
        raise BackendError("Unexpected patient in medical history.")
    return row


def chat(patient_id, message, session_id):
    result = _request(
        "POST",
        "/chat",
        ChatResponse,
        timeout=120,
        json={"patient_id": patient_id, "message": message, "session_id": session_id},
    )
    if result["patient_id"] != patient_id or result["session_id"] != session_id:
        raise BackendError("Unexpected conversation response.")
    return result


def clear_session(session_id):
    _request("DELETE", f"/chat/{quote(session_id, safe='')}", None, status=204)
