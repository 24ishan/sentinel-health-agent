"""Operator credentials may travel only to the fixed local opt-in API."""

import os

import requests

from app.operations import ALERTS, ORIGIN, PATH, ExecutionPage, Overview, operator_key


class SnapshotError(Exception):
    pass


def enabled() -> bool:
    return (
        os.getenv("SENTINEL_OPERATIONS") == "1"
        and os.getenv("SENTINEL_BACKEND_URL", ORIGIN).rstrip("/") == ORIGIN
    )


def snapshot(phrase: str) -> Overview:
    return _read(phrase, PATH, Overview)


def executions(phrase: str, page: int) -> ExecutionPage:
    if type(page) is not int or not 1 <= page <= 2**31:
        raise SnapshotError("Invalid page.")
    return _read(phrase, f"{ALERTS}/{page}", ExecutionPage)


def _read(phrase, path, schema):
    if not enabled():
        raise SnapshotError("Disabled · Requires the local Operations host.")
    try:
        key = operator_key(phrase)
    except ValueError:
        raise SnapshotError("Access denied. Check the temporary phrase.") from None

    try:
        with requests.Session() as client:
            client.trust_env = False
            response = client.get(
                ORIGIN + path,
                headers={"Authorization": "Bearer " + key},
                allow_redirects=False,
                timeout=6,
            )
        if response.status_code == 403:
            raise SnapshotError("Access denied. Check the temporary phrase.")
        if response.status_code == 404:
            raise SnapshotError("Disabled · Start the Operations API host.")
        if response.status_code == 200:
            return schema.model_validate_json(response.content)
    except (requests.RequestException, ValueError):
        pass
    raise SnapshotError("Unavailable · Could not confirm a current snapshot.")
