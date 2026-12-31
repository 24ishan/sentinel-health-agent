"""Browser adapter for the isolated enrollment API. No key or token issuance."""

import asyncio
import secrets
from pathlib import Path
from string import Template
from urllib.parse import parse_qsl

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from httpx import ASGITransport, AsyncClient

from app.backend.staff_onboarding import ORGANIZATION, ROLES, STAFF

HOST = "127.0.0.1"
PORT = 8767
ADDRESS = f"{HOST}:{PORT}"
ORIGIN = f"http://{ADDRESS}"
PAGE = Template(Path(__file__).with_suffix(".html").read_text(encoding="utf-8"))
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}
MESSAGES = {
    200: "Choose an approved subject and staff role.",
    201: "Staff member added locally. No patient access was granted.",
    401: "Authentication failed. Check the phrase or ask the operator to check the session.",
    403: "Provisioning denied. Check administrator access and the approved choices.",
    409: "Identity already reserved. No changes were made.",
    422: "Invalid submission. Use the choices shown.",
    503: "Outcome unconfirmed. Ask the operator to check before submitting again.",
}


def page(status=200):
    def options(values):
        return "".join(f"<option>{v}</option>" for v in values)

    return HTMLResponse(
        PAGE.substitute(
            organization=ORGANIZATION,
            subjects=options(STAFF),
            roles=options(ROLES),
            message=MESSAGES[status],
            state={200: "ready", 201: "success"}.get(status, "error"),
        ),
        status_code=status,
        headers=HEADERS,
    )


def create_ui(api, *, phrase: bytes, bearer: str):
    if len(phrase) < 16 or not phrase.strip() or not bearer:
        raise ValueError("Missing demo setup")
    app = FastAPI(openapi_url=None)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        headers = request.headers
        if (
            headers.getlist("host") != [ADDRESS]
            or request.scope["query_string"]
            or "transfer-encoding" in headers
            or ("origin" in headers and headers.getlist("origin") != [ORIGIN])
        ):
            return Response(status_code=400, headers=HEADERS)
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.get("/")
    async def home():
        return page()

    @app.post("/submit")
    async def submit(request: Request):
        headers = request.headers
        if (
            headers.getlist("origin") != [ORIGIN]
            or "authorization" in headers
            or headers.getlist("content-type") != ["application/x-www-form-urlencoded"]
        ):
            return page(403)
        try:
            async with asyncio.timeout(6):
                data = bytearray()
                async for chunk in request.stream():
                    if len(data) + len(chunk) > 2048:
                        return page(422)
                    data.extend(chunk)
                fields = dict(
                    parse_qsl(
                        data.decode("ascii"),
                        strict_parsing=True,
                        keep_blank_values=True,
                        errors="strict",
                        max_num_fields=3,
                    )
                )
                if set(fields) != {"phrase", "subject", "role"}:
                    return page(422)
                if not secrets.compare_digest(fields.pop("phrase").encode(), phrase):
                    return page(401)
        except ValueError:
            return page(422)
        except Exception:
            return page(503)

        try:
            async with AsyncClient(
                transport=ASGITransport(app=api), base_url=ORIGIN
            ) as client:
                result = await client.post(
                    "/staff",
                    headers={"Authorization": "Bearer " + bearer},
                    json=dict(fields, organization=ORGANIZATION),
                )
            status = result.status_code
            return page(status if status in {201, 401, 403, 409, 422} else 503)
        except Exception:
            return page(503)

    app.mount("/api", api)
    return app


async def serve(app):
    config = uvicorn.Config(
        app,
        host=HOST,
        port=PORT,
        access_log=False,
        proxy_headers=False,
        ws="none",
        workers=1,
        limit_concurrency=8,
        log_level="critical",
        timeout_graceful_shutdown=8,
    )
    web = uvicorn.Server(config)
    timer = asyncio.get_running_loop().call_later(
        600, setattr, web, "should_exit", True
    )
    try:
        print(f"Opening {ORIGIN} for up to ten minutes. Stop with Ctrl+C.")
        await web.serve()
    finally:
        timer.cancel()
    assert web.started
