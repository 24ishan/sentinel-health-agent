"""Shared synthetic scenario. Only sanitized stage data is for display."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI, Response
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from langsmith import tracing_context
from mcp import types

from tests.fixtures.synthetic_mcp_server import build
from tests.security_scenario import bad_signature
from tests.unit import test_authentication as tokens
from tests.unit.test_agent_sessions import Transactions
from tests.unit.test_registry_answer import answer, chunk

with patch("dotenv.load_dotenv"):
    from app.backend.authentication.http import require_identity
    from app.backend.authentication.service import (
        AuthenticationService,
        IdentityBinding,
    )
    from app.backend.authorization.contracts import (
        AuthorizationSnapshot,
        EstablishedIdentity,
        Failure,
        IdentityFact,
        Membership,
        PatientGrant,
    )
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.audit import project_turn
    from app.backend.orchestration.contracts import (
        OutputMode,
        Scope,
        Status,
        Tool,
        Turn,
    )
    from app.backend.orchestration.conversation_store import ConversationStore
    from app.backend.orchestration.graph import Orchestrator
    from app.backend.orchestration.mcp_adapter import MCPExecutor
    from app.backend.orchestration.sessions import Conversations
    from app.backend.services.advice_review import (
        AdviceReview,
        Operation,
        ReviewUnavailable,
        State,
        Target,
    )
    from app.backend.services.alert_enrichment import GeneratedAdvice
    from app.backend.services.alert_ingestion import InvalidEventError, validate_event
    from app.vector_db.registry_answer import ExtractiveAnswer, RegistryAnswer


ORG, PATIENT = "demo-org", "demo-patient"
AGENT, REVIEWER = "demo-nurse", "demo-reviewer"
PERMISSIONS = frozenset({Tool.PROFILE, Tool.ALERTS})
GUIDANCE = "Synthetic guidance: review the fictional signal."


def require(condition):
    if not condition:
        raise RuntimeError("Unexpected demonstration outcome")


def readings():
    reading = dict(
        patient_id=PATIENT,
        timestamp="2026-01-01T00:00:00Z",
        status="CRITICAL",
        heart_rate=132,
        event_id=str(uuid4()),
    )
    normal = dict(reading, event_id=str(uuid4()), status="NORMAL", heart_rate=80)
    return normal, reading


def sample_alert():
    """Exercise validation and a local replay set, without simulating commits."""
    normal, reading = readings()
    rows = {}
    ignored = duplicates = invalid = 0
    for data in (normal, reading, reading.copy(), {}):
        try:
            event = validate_event(data)
        except InvalidEventError:
            invalid += 1
            continue
        if event is None:
            ignored += 1
        elif event.event_id in rows:
            require(rows[event.event_id] == event)
            duplicates += 1
        else:
            rows[event.event_id] = event
    counts = dict(
        alerts=len(rows), ignored=ignored, duplicates=duplicates, invalid=invalid
    )
    require(len(rows) == ignored == duplicates == invalid == 1)
    return next(iter(rows.values())), counts


class Guidelines:
    """Fixed dense-search double. The selector must use the actual returned text."""

    async def search_text(self, query, limit=5):
        return (chunk(GUIDANCE),) if query == "fixture CRITICAL" else ()


async def generate(event, search):
    async def select(instructions, payload):
        (source,) = json.loads(payload)["sources"]
        return answer((source["source_id"], source["content"]))

    result = await RegistryAnswer(search, select).answer(
        f"fixture {event.status}", limit=1
    )
    require(isinstance(result, ExtractiveAnswer))
    (citation,) = result.evidence
    return GeneratedAdvice(f"Simulation only · {event.status} · {citation.quote}")


@asynccontextmanager
async def local_mcp():
    # Exercise the existing SDK fixture and executor without a child or transport.
    server = build()
    yield SimpleNamespace(
        initialize=AsyncMock(
            return_value=SimpleNamespace(
                protocol_version="2025-11-25",
                capabilities=types.ServerCapabilities(tools={}),
            )
        ),
        list_tools=AsyncMock(
            return_value=types.ListToolsResult(tools=await server.list_tools())
        ),
        call_tool=server.call_tool,
    )


def check_alert_scope(call, event):
    require(
        call.scope
        == Scope(
            organization=ORG, patient=PATIENT, principal=AGENT, permissions=PERMISSIONS
        )
        and call.tool is Tool.ALERTS
        and call.patient == event.patient_id
        and type(call.limit) is int
        and call.limit == 1
    )


def read_alert(call, event):
    check_alert_scope(call, event)
    return f"Alert: {event.status}. Alert: synthetic event."


async def binding(issuer, subject):
    principal = {"actor-a": AGENT, "actor-b": REVIEWER}.get(subject)
    if issuer == tokens.ISSUER and principal:
        return IdentityBinding(
            issuer=issuer, subject=subject, principal=principal, active=True
        )


class Host:
    """Private per-run state. Only the host chooses scripts, grants and decisions."""

    def __init__(
        self, key, event, *, alert_id=1, bindings=binding, store=None, profile=None
    ):
        require(event.patient_id == PATIENT)
        self.event = event
        self.target = Target(alert_id, event.event_id, ORG, event.patient_id)
        self.auth = AuthenticationService(tokens.verifier(key), bindings)
        self.access = AuthorizationService(self.snapshot, {"demo": PERMISSIONS})
        self.granted = True
        self.grant_checks = 0
        self.review = AdviceReview(self.review_access, time.monotonic)
        if store is None:
            self.db = Transactions()
            store = ConversationStore(self.db)
        self.store = store
        self.handle = None
        self.profile = (
            profile
            if profile is not None
            else MCPExecutor(enabled=frozenset({Tool.PROFILE}), connect=local_mcp)
        )
        self.script = "summary"
        self.calls = []
        self.outcome = None

    async def snapshot(self, identity, selection):
        self.grant_checks += 1
        # Return the existing grant even for a different requested patient.
        # AuthorizationService must detect the mismatch.
        if identity.principal != AGENT or not self.granted:
            return None
        return AuthorizationSnapshot(
            identity=IdentityFact(principal=AGENT, active=True),
            membership=Membership(
                principal=AGENT, organization=ORG, role="demo", active=True
            ),
            grant=PatientGrant(
                principal=AGENT, organization=ORG, patient=PATIENT, active=True
            ),
        )

    async def revoke(self):
        self.granted = False

    async def verify_idle(self):
        require(all(row.token is None for row in self.db.rows.values()))
        require(self.db.opens == self.db.closes)

    async def alerts(self, call):
        return read_alert(call, self.event)

    async def review_access(self, identity, operation, ref):
        if ref.target != self.target:
            return False
        if operation is Operation.READ:
            scope = await self.access.authorize(
                identity, selectors=dict(organization=ORG, patient=PATIENT)
            )
            return isinstance(scope, Scope) and Tool.ALERTS in scope.permissions
        return identity.principal == REVIEWER and operation in (
            Operation.INSPECT,
            Operation.APPROVE,
            Operation.REJECT,
        )

    async def identity(self, token):
        identity = await self.auth.authenticate(token)
        require(isinstance(identity, EstablishedIdentity))
        return identity

    async def model(self, prompt):
        if self.script != "summary":
            require(prompt.history == ("summary", f"Alert: {self.event.status}"))
        if not prompt.observations:
            tools = {
                "summary": (Tool.PROFILE, Tool.ALERTS),
                "forbidden": (Tool.HISTORY,),
                "unsupported": (Tool.ALERTS,),
                "ambiguous": (Tool.ALERTS,),
            }[self.script]
            calls = [
                dict(
                    id=str(i),
                    name=t.value,
                    args={"limit": 1} if t is Tool.ALERTS else {},
                )
                for i, t in enumerate(tools)
            ]
            return dict(text="", calls=calls)
        observation = prompt.observations[-1]
        require(observation.tool is Tool.ALERTS)
        selection = observation.result.split(".", 1)[0]
        if self.script == "unsupported":
            selection += " invented"
        elif self.script == "ambiguous":
            selection = "Alert:"
        return dict(text=selection, calls=[])

    async def execute(self, call):
        self.calls.append(call.tool)
        if call.tool is Tool.PROFILE:
            profile = await self.profile(call)
            require(profile == "Fictional profile: River Example")
            return profile
        return await self.alerts(call)

    def coordinator(self):
        graph = Orchestrator(
            self.model,
            self.execute,
            enabled=frozenset(Tool),
            output_mode=OutputMode.EXTRACTIVE,
        )
        return Conversations(graph, self.store)

    async def authorized(self, token):
        identity = await self.identity(token)
        scope = await self.access.authorize(
            identity, selectors=dict(organization=ORG, patient=PATIENT)
        )
        require(isinstance(scope, Scope))
        return scope

    def probe(self):
        app = FastAPI(openapi_url=None)

        @app.post("/turn")
        async def turn(selectors: dict, identity=Depends(require_identity(self.auth))):
            scope = await self.access.authorize(identity, selectors=selectors)
            if scope is Failure.DENIED:
                return Response(status_code=403)
            if scope is Failure.DEPENDENCY_FAILURE:
                return Response(status_code=503)
            self.outcome = await self.coordinator().run(
                Turn("summary", self.handle), scope
            )
            code = {
                Status.SUCCESS: 200,
                Status.DENIED: 403,
                Status.INVALID_MODEL_OUTPUT: 502,
            }
            return Response(status_code=code.get(self.outcome.status, 503))

        return app


def credentials(key, subject):
    now = int(time.time())
    return tokens.signed(
        key,
        dict(
            iss=tokens.ISSUER,
            sub=subject,
            aud=tokens.AUD,
            client_id=tokens.CLIENT,
            iat=now,
            exp=now + 60,
            jti=uuid4().hex,
        ),
    )


async def blocked(operation):
    try:
        await operation
    except ReviewUnavailable:
        return
    raise RuntimeError("Expected review denial")


async def run_offline():
    """Return only completed checks and a generic failure on unexpected outcomes."""
    stages = []
    report = dict(mode="offline", complete=False, stages=stages)
    try:
        with tracing_context(enabled=False):
            async with asyncio.timeout(30):
                await exercise(stages)
    except Exception:
        return report
    report["complete"] = True
    return report


async def exercise(stages):
    event, counts = sample_alert()
    stages.append(dict(stage="event_validation", **counts))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    await exercise_host(stages, Host(key, event), key, Guidelines())


async def exercise_host(stages, host, key, search):
    agent = credentials(key, "actor-a")
    reviewer = credentials(key, "actor-b")
    gate = host.review
    generated = await generate(host.event, search)
    stages.append(dict(stage="evidence_selection", result="verified"))
    ref = await gate.submit(host.target, generated, time.monotonic() + 30)
    state = await gate.state(ref)
    require(state is State.PENDING)
    stages.append(dict(stage="private_candidate", state=state.name))
    await blocked(gate.read(await host.identity(agent), ref))
    stages.append(dict(stage="pending_read", result="denied"))

    host.handle = await host.coordinator().create(await host.authorized(agent))
    async with AsyncClient(
        transport=ASGITransport(app=host.probe()), base_url="https://synthetic.invalid"
    ) as client:

        async def check(label, http, status=None, *, token=agent, patient=PATIENT):
            row = await probe_turn(host, client, token, patient, label, http, status)
            stages.append(row)

        await check("invalid_signature", 401, token=bad_signature(agent))
        await check("wrong_patient", 403, patient="unassigned")
        await check("summary", 200, Status.SUCCESS)
        saved = await host.coordinator().load(await host.authorized(agent), host.handle)
        require(saved.history == ("summary", host.outcome.text))
        require(saved.completed_generation == 1)
        stages.append(
            dict(stage="checkpoint_reload", generation=saved.completed_generation)
        )

        with patch.object(host.store, "publish", wraps=host.store.publish) as publish:
            await check("forbidden", 403, Status.DENIED)
            await check("unsupported", 502, Status.INVALID_MODEL_OUTPUT)
            await check("ambiguous", 502, Status.INVALID_MODEL_OUTPUT)
            require(not publish.called)
        current = await host.coordinator().load(
            await host.authorized(agent), host.handle
        )
        require(current == saved)
        await host.verify_idle()
        stages.append(
            dict(stage="checkpoint_preserved", generation=current.completed_generation)
        )

        await release(host, agent, reviewer, ref, generated, stages)
        await host.revoke()
        await check("revoked_grant", 403)
        await blocked(gate.read(await host.identity(agent), ref))
        stages.append(dict(stage="revoked_read", result="denied"))
    await host.verify_idle()


async def release(host, agent, reviewer, ref, generated, stages):
    gate = host.review
    await blocked(gate.decide(await host.identity(agent), ref, Operation.APPROVE))
    require(await gate.state(ref) is State.PENDING)
    stages.append(dict(stage="unauthorized_approval", result="denied"))
    inspected = await gate.inspect(await host.identity(reviewer), ref)
    require(inspected == generated.advice)
    stages.append(dict(stage="review_inspection", result="matched"))
    state = await gate.decide(await host.identity(reviewer), ref, Operation.APPROVE)
    require(state is State.RELEASED)
    stages.append(dict(stage="approval", state=state.name))
    await blocked(gate.decide(await host.identity(reviewer), ref, Operation.APPROVE))
    stages.append(dict(stage="duplicate_approval", result="denied"))
    require(await gate.read(await host.identity(agent), ref) == inspected)
    stages.append(dict(stage="released_read", result="matched"))


async def probe_turn(host, client, token, patient, label, http, status):
    before = host.grant_checks
    operation = uuid4()
    host.outcome = None
    host.calls.clear()
    host.script = label
    response = await client.post(
        "/turn",
        headers={"Authorization": "Bearer " + token},
        json=dict(organization=ORG, patient=patient),
    )
    expected = (
        JSONResponse(
            {"detail": "Authentication required"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        if http == 401
        else Response(status_code=http)
    )
    require(response.status_code == http and response.content == expected.body)
    require(sorted(response.headers.raw) == sorted(expected.raw_headers))
    checks = host.grant_checks - before
    require(checks == (0 if http == 401 else 1))
    row = dict(
        stage=label,
        http=response.status_code,
        grant_checks=checks,
        profile_calls=host.calls.count(Tool.PROFILE),
        alert_reads=host.calls.count(Tool.ALERTS),
    )
    result = host.outcome
    if status is None:
        require(result is None and not host.calls)
    else:
        require(result.status is status)
        audit = project_turn(operation, result)
        require(audit.attempts == len(host.calls))
        if status is Status.SUCCESS:
            require(host.calls == [Tool.PROFILE, Tool.ALERTS])
            require(result.text == f"Alert: {host.event.status}")
        else:
            require(result.text is None)
            require(host.calls == ([] if status is Status.DENIED else [Tool.ALERTS]))
        row.update(
            status=audit.status.value,
            models=audit.models,
            steps=audit.steps,
            requested=audit.requests,
            attempted=audit.attempts,
            completed=audit.completed,
            failed=audit.failed,
            rejected=audit.rejected,
        )
    return row
