"""Opt-in local host for the clinical API plus protected Operations reads."""

import asyncio
import getpass
import hmac
import secrets
import warnings
from datetime import datetime, timezone

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, select, true
from sqlalchemy.dialects.postgresql import aggregate_order_by

from app.backend.services.attempts import (
    ATTEMPTS,
    DETAILS,
    HITS,
    USAGE_FIELDS,
    qualified_alerts,
)
from app.backend.services.enrichment_store import ErrorCode
from app.operations import (
    ALERTS,
    PAGE_SIZE,
    PATH,
    STATES,
    TIMELINE_LIMIT,
    Execution,
    ExecutionPage,
    Overview,
    operator_key,
)

_HEADERS = {"Cache-Control": "no-store"}


def _query():
    from app.backend.models import ClinicalAlert as Alert, IngestionRejection

    # One statement snapshot, independent of the capped clinical history feed.
    return select(
        func.count().label("total"),
        *(
            func.count().filter(Alert.enrichment_status == state.upper()).label(state)
            for state in STATES
        ),
        func.coalesce(func.sum(Alert.enrichment_attempts), 0).label("attempts"),
        select(func.count())
        .select_from(IngestionRejection)
        .scalar_subquery()
        .label("rejections"),
    )


def _include_details(query, page, history):
    # Correlate both key parts. Keep one row per attempt even with two hits.
    d, h = DETAILS.c, HITS.c
    hit = func.json_build_object(
        "rank",
        h.rank,
        "chunk_ref",
        h.chunk_ref,
        "cosine_distance",
        h.cosine_distance,
    )
    hits = (
        select(func.json_agg(aggregate_order_by(hit, h.rank)))
        .where(h.alert_id == d.alert_id, h.attempt == d.attempt)
        .correlate(DETAILS)
        .scalar_subquery()
    )
    return query.outerjoin(
        DETAILS, and_(d.alert_id == page.c.id, d.attempt == history.c.attempt)
    ).add_columns(
        d.attempt.label("detail_attempt"),
        d.model,
        *(d[key] for key in USAGE_FIELDS),
        hits.label("hits"),
    )


async def _with_timeline(session, statement, trace_details):
    # Page first. One statement keeps the parent and its bounded history consistent.
    page = statement.subquery()
    history = (
        select(*(col for col in ATTEMPTS.c if col.name != "alert_id"))
        .where(ATTEMPTS.c.alert_id == page.c.id)
        .order_by(ATTEMPTS.c.attempt.desc())
        .limit(TIMELINE_LIMIT)
        .correlate(page)
        .lateral()
    )
    query = (
        select(page, history)
        .select_from(page.outerjoin(history, true()))
        .order_by(page.c.id.desc(), history.c.attempt)
    )
    if trace_details:
        query = _include_details(query, page, history)
    parents = {}
    for row in (await session.execute(query)).mappings():
        if row["id"] not in parents:
            parents[row["id"]] = {**{k: row[k] for k in page.c.keys()}, "timeline": []}
        if row["attempt"] is not None:
            record = {k: row[k] for k in history.c.keys()}
            if trace_details and row["detail_attempt"] is not None:
                record["details"] = {
                    "hits": row["hits"] or [],
                    "model": row["model"],
                    **{key: row[key] for key in USAGE_FIELDS},
                }
            parents[row["id"]]["timeline"].append(record)
    return list(parents.values())


async def _executions(session, page, salt, trace_attempts=False, trace_details=False):
    from app.backend.models import ClinicalAlert as Alert

    table = Alert.__table__
    c = (qualified_alerts(table) if trace_attempts else table).c
    statement = (
        select(
            c.id,
            c.enrichment_status.label("state"),
            c.event_timestamp.label("event_at"),
            c.timestamp.label("recorded_at"),
            c.enrichment_attempts.label("attempts"),
            c.next_retry_at,
            c.lease_expires_at,
            c.enriched_at,
            c.last_error_code,
        )
        .where(c.enrichment_status != "LEGACY")
        .order_by(c.id.desc())
        .limit(PAGE_SIZE + 1)
        .offset((page - 1) * PAGE_SIZE)
    )
    if trace_attempts:
        rows = await _with_timeline(session, statement, trace_details)
    else:
        rows = (await session.execute(statement)).mappings().all()
    items = []
    for source in rows[:PAGE_SIZE]:
        row = dict(source)
        raw_id = str(row.pop("id")).encode("ascii")
        reference = hmac.digest(salt, raw_id, "sha256").hex()[:16]
        error = row.pop("last_error_code")
        if error == ErrorCode.PATIENT_MISSING.value:
            error = ErrorCode.CONTEXT_UNAVAILABLE.value
        elif error is not None and error not in ErrorCode.__members__:
            error = "OTHER"
        items.append(Execution(reference=reference, error=error, **row))
    return ExecutionPage(
        observed_at=datetime.now(timezone.utc),
        items=items,
        detail_reads=trace_details,
        has_more=len(rows) > PAGE_SIZE,
    )


def enable_overview(
    app: FastAPI, phrase: str, *, trace_attempts=False, trace_details=False
) -> None:
    expected = b"Bearer " + operator_key(phrase).encode("ascii")
    salt = secrets.token_bytes(32)
    statement = _query()

    async def read(request, page=None):
        values = request.headers.getlist("authorization")
        if (
            request.scope["query_string"]
            or len(values) != 1
            or not secrets.compare_digest(values[0].encode("latin-1"), expected)
        ):
            return Response(status_code=403, headers=_HEADERS)
        if page is not None and (
            len(page) > 10
            or not page.isascii()
            or not page.isdecimal()
            or not 1 <= int(page) <= 2**31
        ):
            return Response(status_code=400, headers=_HEADERS)
        try:
            async with asyncio.timeout(4):
                async with request.app.state.session_factory() as session:
                    if page is not None:
                        data = await _executions(
                            session,
                            int(page),
                            salt,
                            trace_attempts or trace_details,
                            trace_details,
                        )
                        if getattr(app.state, "scripted_attempts", False) is True:
                            data = data.model_copy(update={"scripted": True})
                        elif getattr(app.state, "verified_ollama", False) is True:
                            data = data.model_copy(update={"verified_ollama": True})
                    else:
                        data = await _overview(session, statement)
            return JSONResponse(
                data.model_dump(mode="json", exclude_unset=True), headers=_HEADERS
            )
        except Exception:
            return Response(status_code=503, headers=_HEADERS)

    @app.get(PATH, include_in_schema=False)
    async def overview(request: Request):
        return await read(request)

    @app.get(ALERTS + "/{page}", include_in_schema=False)
    async def alerts(request: Request, page: str):
        return await read(request, page)


async def _overview(session, statement):
    result = await session.execute(statement)
    row = dict(result.mappings().one())
    total = row.pop("total")
    data = Overview(observed_at=datetime.now(timezone.utc), **row)
    if data.alerts != total:
        raise ValueError("Unrecognized enrichment state")
    return data


def main(*, trace_attempts=False, trace_details=False):
    import uvicorn

    from app.backend.main import app

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        enable_overview(
            app,
            getpass.getpass("Temporary Operations phrase: "),
            trace_attempts=trace_attempts,
            trace_details=trace_details,
        )
    uvicorn.run(app, host="127.0.0.1", port=8000, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument(
        "--trace-attempts", action="store_true", help="Read 007 history"
    )
    parser.add_argument(
        "--trace-details", action="store_true", help="Read 007 and 008 history"
    )
    main(**vars(parser.parse_args()))
