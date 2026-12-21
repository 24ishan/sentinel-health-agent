"""Loopback-only learning aid. Run as a module after review."""

import asyncio
import time
from pathlib import Path
from string import Template
from uuid import uuid4

import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from httpx import ASGITransport, AsyncClient
from langsmith import tracing_context

from tests.security_scenario import (
    EXPECTED,
    TARGET,
    ProbeTrace,
    Tool,
    bad_signature,
    build_probe,
)
from tests.unit import test_authentication as tokens
from tests.unit.test_authorization_reader import Sessions, rows


HOST = "127.0.0.1"
PORT = 8765
ADDRESS = f"{HOST}:{PORT}"
PAGE = Template(Path(__file__).with_suffix(".html").read_text(encoding="utf-8"))
CASES = {
    "profile": ("Read a profile", "Assigned patient · Profile tool"),
    "patient": ("Change patient", "Unassigned patient · Profile tool"),
    "signature": ("Tamper with signature", "Assigned patient · Altered signature"),
    "history": ("Request medical history", "Assigned patient · History tool"),
}
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}


async def run_case(key, case):
    now = int(time.time())
    token = tokens.signed(
        key,
        dict(
            iss=tokens.ISSUER,
            sub=tokens.BINDING.subject,
            aud=tokens.AUD,
            client_id=tokens.CLIENT,
            iat=now,
            exp=now + 60,
            jti=uuid4().hex,
        ),
    )
    if case == "signature":
        token = bad_signature(token)

    # A single assigned patient. The readers still validate the returned facts.
    target = dict(TARGET, patient="Gamma") if case == "patient" else TARGET
    binding = dict(
        issuer=tokens.ISSUER,
        subject=tokens.BINDING.subject,
        principal=EXPECTED.principal,
        active=True,
        identity_principal=EXPECTED.principal,
        identity_active=True,
    )
    grant = dict(
        **TARGET,
        principal=EXPECTED.principal,
        role_name="viewer",
        identity_active=True,
        membership_active=True,
        organization_active=True,
        owner_active=True,
        grant_active=True,
    )
    sessions = Sessions(rows(binding), rows(grant) if target == TARGET else rows())
    trace = ProbeTrace(proposed=Tool.HISTORY if case == "history" else Tool.PROFILE)
    probe = build_probe(key, tokens.ISSUER, sessions, sessions, trace)
    async with AsyncClient(
        transport=ASGITransport(app=probe), base_url="https://synthetic.invalid"
    ) as client:
        response = await client.post(
            "/probe", headers={"Authorization": "Bearer " + token}, json=target
        )
    return response.status_code, trace.events


def page(case=None, status=None, events=()):
    # Only static labels and observed counters cross the browser boundary.
    buttons = "".join(
        f'<button formaction="/run/{name}" aria-pressed="{str(case == name).lower()}">'
        f"{title}<small>{detail}</small></button>"
        for name, (title, detail) in CASES.items()
    )
    stages = [
        ("signature", "Verify token signature and claims"),
        ("binding", "Resolve external identity"),
        ("grant", "Check patient access"),
        ("agent", "Enter the LangGraph agent"),
        ("model", "Check the model’s tool request"),
        ("executor", "Run the synthetic tool"),
    ]
    stop = events[-1] if events and status in (401, 403) else None
    steps = ""
    for name, label in stages:
        state = "Skipped" if status else "Waiting"
        if name in events:
            state = "Stopped" if name == stop else "Passed"
        steps += f'<li class="{state}">{label}<b>{state}</b></li>'
    return HTMLResponse(
        PAGE.substitute(
            buttons=buttons,
            steps=steps,
            outcome=f"HTTP {status}" if status else "Ready",
            agent=events.count("agent"),
            executor=events.count("executor"),
        ),
        status_code=status or 200,
        headers=HEADERS,
    )


def create_app():
    app = FastAPI(openapi_url=None)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        headers = request.headers
        if (
            headers.getlist("host") != [ADDRESS]
            or request.scope["query_string"]
            or "authorization" in headers
            or "transfer-encoding" in headers
            or headers.getlist("content-length") not in ([], ["0"])
            or (
                request.method == "POST"
                and headers.getlist("origin") != ["http://" + ADDRESS]
            )
        ):
            return Response(status_code=400)
        return await call_next(request)

    @app.get("/")
    async def home():
        return page()

    @app.post("/run/{case}")
    async def run(case: str):
        if case not in CASES:
            return Response(status_code=404)
        try:
            with tracing_context(enabled=False):
                async with asyncio.timeout(5):
                    status, events = await run_case(key, case)
            if status in (200, 401, 403):
                return page(case, status, events)
        except Exception:
            # Suppress internal exception details, including any credential context.
            pass
        return HTMLResponse(
            "Demo unavailable. Return to the scenario list.",
            status_code=503,
            headers=HEADERS,
        )

    return app


def main():
    uvicorn.run(
        create_app(),
        host=HOST,
        port=PORT,
        access_log=False,
        proxy_headers=False,
        ws="none",
        workers=1,
        limit_concurrency=8,
        log_level="critical",
    )


if __name__ == "__main__":
    main()
