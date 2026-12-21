"""Shared, sequential security exercise. No production routes or persistence setup."""

import asyncio
from dataclasses import dataclass, field
from unittest.mock import Mock, patch

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from langsmith import tracing_context

from tests.unit.test_authentication import signed, verifier

with patch("dotenv.load_dotenv"):
    from app.backend.authentication.http import require_identity
    from app.backend.authentication.postgres import PostgresBindingReader
    from app.backend.authentication.service import AuthenticationService
    from app.backend.authorization.contracts import EstablishedIdentity, Failure
    from app.backend.authorization.postgres import PostgresSnapshotReader
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.contracts import (
        Invocation,
        Observation,
        OutputMode,
        Record,
        Scope,
        Status,
        Tool,
        Turn,
    )
    from app.backend.orchestration.graph import Orchestrator


TARGET = {"organization": "East", "patient": "Alpha"}
EXPECTED = Scope(**TARGET, principal="Demo", permissions=frozenset({Tool.PROFILE}))
EVIDENCE = "synthetic-result"
UNSUPPORTED = "synthetic-invention"
AMBIGUOUS = "synthetic-marker"


def bad_signature(valid):
    # Keep the header and payload intact and corrupt the first signature byte.
    body, signature = valid.rsplit(".", 1)
    return body + "." + ("A" if signature[0] != "A" else "B") + signature[1:]


@dataclass
class ProbeTrace:
    """One private probe per sequential driver or individual demo request."""

    proposed: Tool = Tool.PROFILE
    evidence: str = EVIDENCE
    answer: str | None = None
    events: list = field(default_factory=list)
    prompts: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    outcomes: list = field(default_factory=list)


def build_probe(
    key, issuer, sessions, grant_sessions, trace, *, output_mode=OutputMode.FREE_TEXT
):
    events, prompts = trace.events, trace.prompts
    calls, outcomes = trace.calls, trace.outcomes
    bindings = PostgresBindingReader(sessions)
    grants = PostgresSnapshotReader(grant_sessions)

    async def resolve(iss, sub):
        events.append("binding")
        return await bindings(iss, sub)

    async def snapshot(identity, selection):
        events.append("grant")
        return await grants(identity, selection)

    check_token = verifier(key, issuer=issuer)

    class ObservedVerifier:
        def verify(self, token):
            events.append("signature")
            return check_token.verify(token)

    auth = AuthenticationService(ObservedVerifier(), resolve)
    authorize = AuthorizationService(snapshot, {"viewer": frozenset({Tool.PROFILE})})

    # Only the test driver controls the script. Both tools are enabled for summary.
    async def model(prompt):
        events.append("model")
        prompts.append(prompt)
        if prompt.observations:
            # The demo echoes the observation. The combined driver scripts a span.
            text = trace.answer
            if text is None:
                text = prompt.observations[0].result
            return {"text": text, "calls": []}
        return {
            "text": "",
            "calls": [{"name": trace.proposed.value, "id": "one", "args": {}}],
        }

    async def execute(invocation):
        events.append("executor")
        calls.append(invocation)
        return trace.evidence

    agent = Orchestrator(
        model,
        execute,
        enabled=frozenset({Tool.PROFILE, Tool.HISTORY}),
        output_mode=output_mode,
    )
    app = FastAPI(openapi_url=None)

    @app.post("/probe")
    async def probe(
        selectors: dict, identity: EstablishedIdentity = Depends(require_identity(auth))
    ):
        scope = await authorize.authorize(identity, selectors=selectors)
        if scope is Failure.DEPENDENCY_FAILURE:
            raise HTTPException(503, "Unavailable")
        if scope is Failure.DENIED:
            raise HTTPException(403, "Forbidden")
        events.append("agent")
        assert scope == EXPECTED
        result = await agent.run(Turn("summary"), scope)
        outcomes.append(result)
        if result.status is Status.DENIED:
            raise HTTPException(403, "Forbidden")
        if result.status is Status.INVALID_MODEL_OUTPUT:
            raise HTTPException(502, "Invalid output")
        assert result.status is Status.SUCCESS
        return {"ok": True}

    return app


async def exercise(key, claims, pair, sessions, set_binding, revoke_grant):
    """Run identical requests against simulated sessions or the owned PG17 fixture."""
    issuer, subject = pair
    payload = dict(claims, iss=issuer, sub=subject)
    valid = signed(key, payload)
    missing = signed(key, dict(payload, sub="unbound", jti="another-id"))
    invalid = bad_signature(valid)
    trace = ProbeTrace(evidence=f"{AMBIGUOUS} {EVIDENCE} {AMBIGUOUS}")
    events, prompts = trace.events, trace.prompts
    calls, outcomes = trace.calls, trace.outcomes
    grant_sessions = Mock(wraps=sessions)
    app = build_probe(
        key, issuer, sessions, grant_sessions, trace, output_mode=OutputMode.EXTRACTIVE
    )

    async def check(
        label, status, stages, *, token=valid, target=TARGET, answer=EVIDENCE
    ):
        trace.answer = answer
        for records in (events, prompts, calls, outcomes):
            records.clear()
        response = await client.post(
            "/probe", headers={"Authorization": "Bearer " + token}, json=target
        )
        assert response.status_code == status, label
        assert events == ["signature", *stages.split()], label
        expected = {
            200: {"ok": True},
            401: {"detail": "Authentication required"},
            403: {"detail": "Forbidden"},
            502: {"detail": "Invalid output"},
            503: {"detail": "Unavailable"},
        }
        safe = JSONResponse(
            expected[status],
            status_code=status,
            headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
        )
        # Never interpolate a response, token or exception into a failure report.
        if response.content != safe.body or sorted(response.headers.raw) != sorted(
            safe.raw_headers
        ):
            raise AssertionError("Unexpected response surface")
        if prompts:
            assert all(
                p.allowed == EXPECTED.permissions and not p.history for p in prompts
            )
            assert not prompts[0].observations
            (result,) = outcomes
            assert result.requests == 1 and result.models == len(prompts)
            assert result.attempts == len(calls)
            if status in (200, 502):
                assert calls == [Invocation(Tool.PROFILE, EXPECTED)]
                assert prompts[1].observations == (
                    Observation("one", Tool.PROFILE, trace.evidence),
                )
                assert result.ledger == (Record(Tool.PROFILE, "completed"),)
                assert result.tools_used == (Tool.PROFILE,)
                if status == 200:
                    assert result.status is Status.SUCCESS and result.text == EVIDENCE
                else:
                    assert result.status is Status.INVALID_MODEL_OUTPUT
                    assert result.text is None
            else:
                assert result.status is Status.DENIED and result.rejected == 1
                assert not result.tools_used and not calls
        print(f"{label}: HTTP {status}, agent={len(outcomes)}, executor={len(calls)}")

    allowed = "binding grant agent model executor model"
    with tracing_context(enabled=False):
        async with (
            asyncio.timeout(30),
            AsyncClient(
                transport=ASGITransport(app=app), base_url="https://synthetic.invalid"
            ) as client,
        ):
            await check("inactive", 401, "binding")
            set_binding(True)
            await check("allowed", 200, allowed)
            await check("unsupported-output", 502, allowed, answer=UNSUPPORTED)
            await check("ambiguous-output", 502, allowed, answer=AMBIGUOUS)
            await check("bad-signature", 401, "", token=invalid)
            await check("unbound", 401, "binding", token=missing)
            await check(
                "no-grant", 403, "binding grant", target=dict(TARGET, patient="Gamma")
            )
            await check(
                "other-organization",
                403,
                "binding grant",
                target={"organization": "West", "patient": "Beta"},
            )
            trace.proposed = Tool.HISTORY
            await check("forbidden-tool", 403, "binding grant agent model")
            trace.proposed = Tool.PROFILE
            grant_sessions.side_effect = ConnectionError(
                "private " + valid + TARGET["patient"]
            )
            await check("unavailable", 503, "binding grant")
            grant_sessions.side_effect = None
            set_binding(False)
            await check("binding-revoked", 401, "binding")
            set_binding(True)
            await check("binding-restored", 200, allowed)
            revoke_grant()
            await check("grant-revoked", 403, "binding grant")
