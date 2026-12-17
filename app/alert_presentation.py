"""Display-only formatting for alert readers. Never substitute text in API data."""

_FALLBACK = {
    "LEGACY": "AI advice unavailable",
    "PENDING": "AI advice pending",
    "PROCESSING": "Generating AI advice",
    "RETRY_PENDING": "AI advice temporarily unavailable",
    "FAILED": "AI advice unavailable",
    "COMPLETED": "AI advice unavailable",
}


def enrichment_label(state: object) -> str:
    if not isinstance(state, str) or not state.strip():
        return "LEGACY"
    return state if state in _FALLBACK else "UNKNOWN"


def advice_text(advice: object, state: object, *, advice_prefix: str = "") -> str:
    # Check the type before any truth test: pandas.NA has ambiguous truthiness.
    if isinstance(advice, str) and advice.strip().casefold() not in {
        "",
        "none",
        "nan",
        "<na>",
    }:
        return advice_prefix + advice
    return _FALLBACK.get(enrichment_label(state), "AI advice unavailable")


def display_alert(alert: dict) -> dict:
    """Project only the dashboard fields, including for older history responses."""
    state = enrichment_label(alert.get("enrichment_status"))
    return {
        "timestamp": alert["timestamp"],
        "patient_id": alert.get("patient_id"),
        "heart_rate": alert["heart_rate"],
        "status": alert["status"],
        "enrichment_status": state,
        "ai_advice": advice_text(alert.get("ai_advice"), state),
    }
