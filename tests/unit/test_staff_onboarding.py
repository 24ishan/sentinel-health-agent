"""Real signatures and in-process HTTP, with a serialized in-memory SQL double."""

import asyncio
import secrets
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Boolean, create_engine, text
from sqlalchemy.exc import IntegrityError

with patch("dotenv.load_dotenv"):
    from app.backend import staff_onboarding as staff
    from app.backend.authentication.postgres import PostgresBindingReader
    from app.backend.authentication.service import AuthenticationService
    from app.backend.authorization.contracts import EstablishedIdentity, Failure
    from app.backend.authorization.postgres import PostgresSnapshotReader
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.contracts import Tool
    from tests import staff_demo as demo
    from tests.staff_setup import bootstrap, credential, verifier
    from tests.unit.test_authentication import key as key

ENROLL = dict(organization=staff.ORGANIZATION, subject="staff-one", role="viewer")


class Sessions:
    """Exercise statement order, unique keys and rollback without PG or migrations."""

    def __init__(self):
        self.engine = create_engine("sqlite://")
        self.lock = asyncio.Lock()
        self.fail = None
        self.locks = []
        with self.engine.begin() as db:
            db.exec_driver_sql("ATTACH DATABASE ':memory:' AS public")
            for definition in (
                "identities(principal PRIMARY KEY,active)",
                "organizations(organization PRIMARY KEY,active)",
                "memberships(organization,principal,role_name,active,PRIMARY KEY(organization,principal))",
                "identity_bindings(issuer,subject,principal,active,PRIMARY KEY(issuer,subject))",
                "patient_owners(organization,patient,active)",
                "patient_grants(organization,principal,patient,active)",
            ):
                db.exec_driver_sql("CREATE TABLE public.auth_" + definition)

    @asynccontextmanager
    async def __call__(self):
        yield self

    async def connection(self, **options):
        pass

    @asynccontextmanager
    async def begin(self):
        async with self.lock:
            with self.engine.begin() as db:
                self.db = db
                await asyncio.sleep(0)
                yield self
                if self.fail == "commit":
                    raise RuntimeError("private")

    async def execute(self, statement, params):
        sql, _, locks = str(statement).partition("FOR SHARE OF ")
        if locks:
            self.locks.append(locks.strip())
        if self.fail and self.fail in sql:
            raise RuntimeError("private")
        query = text(sql)
        if "SELECT b.issuer" in sql:
            query = (
                query.columns(active=Boolean, identity_active=Boolean)
                if "identity_active" in sql
                else query.columns(active=Boolean)
            )
        try:
            return self.db.execute(query, params)
        except IntegrityError as exc:
            if exc.orig.sqlite_errorname in (
                "SQLITE_CONSTRAINT_PRIMARYKEY",
                "SQLITE_CONSTRAINT_UNIQUE",
            ):
                exc.orig.sqlstate = "23505"
            raise

    async def scalar(self, statement, params):
        return (await self.execute(statement, params)).scalar_one_or_none()

    def change(self, sql):
        with self.engine.begin() as db:
            db.exec_driver_sql(sql)

    def snapshot(self):
        with self.engine.connect() as db:
            return tuple(
                db.exec_driver_sql("SELECT * FROM public.auth_" + name).all()
                for name in (
                    "identities",
                    "memberships",
                    "identity_bindings",
                    "patient_grants",
                    "patient_owners",
                    "organizations",
                )
            )


@pytest.fixture
def sessions():
    state = Sessions()
    asyncio.run(bootstrap(state))
    yield state
    state.engine.dispose()


def client(sessions, key):
    api = staff.create_api(sessions, verifier(key))
    return AsyncClient(transport=ASGITransport(app=api), base_url=demo.ORIGIN)


def auth(key, subject=staff.ADMIN_SUBJECT, **extra):
    return {"Authorization": "Bearer " + credential(key, subject, **extra)}


def send(sessions, key, body=ENROLL, headers=None, **kwargs):
    async def run():
        async with client(sessions, key) as c:
            return await c.post(
                "/staff",
                headers=auth(key) if headers is None else headers,
                **(kwargs or {"json": body}),
            )

    return asyncio.run(run())


@pytest.mark.parametrize("role", staff.ROLES)
def test_provision_and_authenticate_without_privileges(sessions, key, role):
    assert send(sessions, key, dict(ENROLL, role=role)).status_code == 201
    assert sessions.locks == ["b, i", "m, o"]
    identities, members, bindings, grants, owners, orgs = sessions.snapshot()
    assert len(identities) == len(members) == len(bindings) == 2
    assert (staff.ORGANIZATION, "TrainingOne", role, 1) in members
    assert not grants and not owners and len(orgs) == 1

    async def check():
        service = AuthenticationService(verifier(key), PostgresBindingReader(sessions))
        actor = await service.authenticate(credential(key, "staff-one"))
        assert actor == EstablishedIdentity(principal="TrainingOne")
        access = AuthorizationService(
            PostgresSnapshotReader(sessions), {role: frozenset({Tool.PROFILE})}
        )
        assert (
            await access.authorize(
                actor,
                selectors=dict(organization=staff.ORGANIZATION, patient="Synthetic"),
            )
            is Failure.DENIED
        )

    asyncio.run(check())
    assert (
        send(
            sessions, key, dict(ENROLL, subject="staff-two"), auth(key, "staff-one")
        ).status_code
        == 403
    )
    assert sessions.snapshot()[0] == identities


def test_missing_invalid_unbound_expired_and_claimed_role(sessions, key):
    before = sessions.snapshot()
    for headers in (
        {},
        {"Authorization": "Bearer invalid"},
        auth(key, "staff-one"),
        auth(key, role="administrator"),
        auth(key, iat=1, exp=2),
        list(auth(key).items()) * 2,
    ):
        response = send(sessions, key, headers=headers)
        assert (
            response.status_code == 401
            and response.headers["www-authenticate"] == "Bearer"
        )
    assert sessions.snapshot() == before


@pytest.mark.parametrize(
    "change,status",
    [
        ("UPDATE public.auth_identity_bindings SET active=false", 401),
        ("UPDATE public.auth_identities SET active=false", 401),
        ("UPDATE public.auth_organizations SET active=false", 403),
        ("UPDATE public.auth_memberships SET active=false", 403),
        ("UPDATE public.auth_memberships SET role_name='viewer'", 403),
    ],
)
def test_revoked_or_demoted(sessions, key, change, status):
    headers = auth(key)
    sessions.change(change)
    before = sessions.snapshot()
    assert send(sessions, key, headers=headers).status_code == status
    assert sessions.snapshot() == before


@pytest.mark.parametrize(
    "fields,status",
    [
        (dict(organization="West"), 403),
        (dict(role="administrator"), 403),
        (dict(role="Viewer"), 403),
        (dict(subject="unapproved"), 403),
        (dict(subject=staff.ADMIN_SUBJECT), 403),
        (dict(subject="staff-one "), 422),
        (dict(role=None), 422),
        (dict(subject=1), 422),
        (dict(admin=True), 422),
        (dict(principal=staff.ADMIN), 422),
        (dict(issuer=staff.ISSUER), 422),
    ],
)
def test_policy_and_schema(sessions, key, fields, status):
    before = sessions.snapshot()
    assert send(sessions, key, ENROLL | fields).status_code == status
    assert sessions.snapshot() == before


@pytest.mark.parametrize(
    "payload,status",
    [
        (
            b'{"role":"administrator","role":"viewer","subject":"staff-one","organization":"Training"}',
            422,
        ),
        (b"{}", 422),
        (b"\xff", 422),
        (b"x" * 1025, 413),
    ],
)
def test_malformed(sessions, key, payload, status):
    result = send(
        sessions,
        key,
        headers=auth(key) | {"Content-Type": "application/json"},
        content=payload,
    )
    assert result.status_code == status and not result.content


@pytest.mark.parametrize("active", [0, 1])
def test_binding_already_reserved_rolls_back_both_prior_inserts(sessions, key, active):
    sessions.change(
        f"INSERT INTO public.auth_identity_bindings VALUES ('{staff.ISSUER}','staff-one','{staff.ADMIN}',{active})"
    )
    before = sessions.snapshot()
    assert send(sessions, key).status_code == 409
    assert sessions.snapshot() == before


@pytest.mark.parametrize(
    "stage",
    [
        "SELECT b.issuer",
        "INSERT INTO public.auth_memberships",
        "INSERT INTO public.auth_identity_bindings",
        "commit",
    ],
)
def test_failure_has_no_partial_writes(sessions, key, stage):
    before = sessions.snapshot()
    sessions.fail = stage
    result = send(sessions, key)
    assert result.status_code == 503 and not result.content
    assert sessions.snapshot() == before


def test_concurrent_attempts_and_duplicate_role_change(sessions, key):
    async def run():
        async with client(sessions, key) as c:
            return await asyncio.gather(
                *(c.post("/staff", headers=auth(key), json=ENROLL) for _ in range(2))
            )

    assert sorted(r.status_code for r in asyncio.run(run())) == [201, 409]
    before = sessions.snapshot()
    assert send(sessions, key, dict(ENROLL, role="monitor")).status_code == 409
    assert sessions.snapshot() == before and len(before[0]) == 2


def test_ui_requires_phrase_and_valid_bearer(sessions, key, caplog):
    phrase = secrets.token_hex(16)
    token = credential(key)
    form = dict(phrase=phrase, role="monitor", subject="staff-two")

    async def run():
        api = staff.create_api(sessions, verifier(key))
        app = demo.create_ui(api, phrase=phrase.encode(), bearer=token)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url=demo.ORIGIN
        ) as c:
            home = await c.get("/")
            assert home.status_code == 200 and 'type="password"' in home.text
            assert all(name in home.text for name in (*staff.STAFF, *staff.ROLES))
            for path in ("/docs", "/openapi.json", "/token", "/bootstrap", "/patients"):
                assert (await c.get(path)).status_code == 404
            assert (await c.post("/api/staff", json=ENROLL)).status_code == 401
            assert (await c.post("/submit", data=form)).status_code == 403
            assert (
                await c.post(
                    "/submit", data=form, headers={"Origin": "https://other.invalid"}
                )
            ).status_code == 400
            assert (
                await c.get("/", headers={"Host": "outside.invalid"})
            ).status_code == 400
            assert (await c.get("/?debug=1")).status_code == 400
            c.headers["Origin"] = demo.ORIGIN
            for changed, status, message in [
                (dict(phrase="wrong"), 401, "Authentication failed"),
                (dict(role="administrator"), 403, "denied"),
                (dict(subject="<untrusted>"), 403, "denied"),
                (dict(admin="true"), 422, "Invalid submission"),
                ({}, 201, "Staff member added locally"),
                ({}, 409, "already reserved"),
            ]:
                response = await c.post("/submit", data=form | changed)
                assert response.status_code == status and message in response.text
                assert response.headers["cache-control"] == "no-store"
                assert (
                    "frame-ancestors 'none'"
                    in response.headers["content-security-policy"]
                )
                assert "set-cookie" not in response.headers
                assert "<untrusted>" not in response.text
                assert not any(
                    secret in response.text
                    for secret in (phrase, token, "Bearer ", "private")
                )
            sessions.fail = "SELECT b.issuer"
            assert (await c.post("/submit", data=form)).status_code == 503
            sessions.fail = None
            sessions.change("UPDATE public.auth_identity_bindings SET active=false")
            assert (await c.post("/submit", data=form)).status_code == 401

    asyncio.run(run())
    assert not any(secret in caplog.text for secret in (phrase, token))


def test_misdirected_binding_cannot_become_an_admin_alias(sessions, key):
    sessions.change(
        f"INSERT INTO public.auth_identity_bindings VALUES ('{staff.ISSUER}','staff-one','{staff.ADMIN}',true)"
    )
    before = sessions.snapshot()
    assert (
        send(
            sessions, key, dict(ENROLL, subject="staff-two"), auth(key, "staff-one")
        ).status_code
        == 401
    )
    assert sessions.snapshot() == before


def test_signature_tampering_never_reaches_binding(sessions, key):
    body, signature = credential(key).rsplit(".", 1)
    altered = ("A" if signature[0] != "A" else "B") + signature[1:]
    response = send(
        sessions, key, headers={"Authorization": f"Bearer {body}.{altered}"}
    )
    assert response.status_code == 401 and not sessions.locks


def test_provision_through_mounted_api(sessions, key):
    async def run():
        api = staff.create_api(sessions, verifier(key))
        app = demo.create_ui(
            api, phrase=secrets.token_bytes(32), bearer=credential(key)
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url=demo.ORIGIN
        ) as c:
            assert (
                await c.post("/api/staff", json=ENROLL, headers=auth(key))
            ).status_code == 201
            assert (
                await c.post("/api/staff", json=ENROLL, headers=auth(key))
            ).status_code == 409
            assert (await c.get("/api/docs")).status_code == 404

    asyncio.run(run())


def test_loopback_launcher_is_bounded_and_mocked():
    from unittest.mock import AsyncMock

    with patch.object(demo.uvicorn, "Server") as server:
        server.return_value.serve = AsyncMock()
        asyncio.run(demo.serve(object()))
        config = server.call_args.args[0]
        assert (
            config.host == "127.0.0.1" and config.port == 8767 and config.workers == 1
        )
        assert (
            not config.access_log and not config.proxy_headers and config.ws == "none"
        )
        server.return_value.serve.assert_awaited_once()
