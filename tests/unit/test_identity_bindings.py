"""Standalone resource server with real signatures, ASGI and fake database I/O."""

import asyncio
import logging
from contextlib import asynccontextmanager
from unittest.mock import Mock, patch

import pytest
from fastapi import Depends, FastAPI, HTTPException
from httpx import ASGITransport, Request
from sqlalchemy.dialects.postgresql import asyncpg
from sqlalchemy.exc import SQLAlchemyError

import test_authentication as tokens
from test_authorization_reader import Sessions, rows

with patch("dotenv.load_dotenv"):
    from app.backend.authentication.http import require_identity
    from app.backend.authentication.postgres import PostgresBindingReader
    from app.backend.authentication.service import (
        AuthenticationService,
        IdentityBinding,
    )
    from app.backend.authorization.contracts import EstablishedIdentity, Failure
    from app.backend.authorization.postgres import PostgresSnapshotReader
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.contracts import Tool

key = tokens.key
claims = tokens.claims
BINDING = tokens.BINDING
PAIR = dict(issuer=BINDING.issuer, subject=BINDING.subject)
ROW = dict(
    **BINDING.model_dump(), identity_principal=BINDING.principal, identity_active=True
)


def read(sessions, **pair):
    return asyncio.run(PostgresBindingReader(sessions)(**(pair or PAIR)))


def test_exact_parameterized_lookup():
    pair = dict(issuer="https://issuer.invalid/T", subject="a'OR'1'='1")
    sessions = Sessions(rows(dict(ROW, **pair)))
    assert read(sessions, **pair) == IdentityBinding(
        **pair, principal="local-A", active=True
    )
    sessions.execute.assert_awaited_once()
    statement, params = sessions.execute.await_args.args
    compiled = statement.compile(dialect=asyncpg.dialect())
    sql = " ".join(str(compiled).split())
    assert params == pair and compiled.params.keys() == pair.keys()
    for field, value in pair.items():
        assert value not in sql
        index = compiled.positiontup.index(field) + 1
        assert f"b.{field} = $" + str(index) in sql
    assert sql.count("SELECT") == 1 and "LIMIT" not in sql
    assert "JOIN public.auth_identities AS i ON i.principal = b.principal" in sql
    assert "AND b.active AND i.active" in sql
    sessions.connection.assert_awaited_once_with(
        execution_options={"isolation_level": "READ COMMITTED"}
    )
    assert sessions.events == ["open", "begin", "commit", "close"]


@pytest.mark.parametrize(
    "change",
    [
        {"issuer": None},
        {"issuer": "http://issuer.invalid"},
        {"issuer": "https://user@issuer.invalid"},
        {"issuer": "https://issuer.invalid?x"},
        {"issuer": "https://issuer.invalid#x"},
        {"issuer": "https://issuer.invalid\\x"},
        {"issuer": "https://"},
        {"subject": b"abc"},
        {"subject": ""},
        {"subject": "x" * 257},
        {"subject": "nonasciié"},
        {"subject": "a b"},
    ],
)
def test_invalid_pair_never_queries(change):
    sessions = Sessions()
    assert read(sessions, **{**PAIR, **change}) is None
    assert sessions.events == []


@pytest.mark.parametrize(
    "change",
    [
        {"issuer": tokens.SECOND},
        {"issuer": BINDING.issuer.upper()},
        {"subject": BINDING.subject.lower()},
        {"subject": 1},
        {"principal": "other"},
        {"identity_principal": "other"},
        {"principal": "bad id", "identity_principal": "bad id"},
        {"identity_active": 1},
        {"active": 1},
        {"active": None},
        {"identity_active": False},
        {"active": False},
        {"role": "admin"},
    ],
)
def test_inactive_malformed_or_inconsistent_result(change):
    assert read(Sessions(rows(dict(ROW, **change)))) is None


def test_missing_and_ambiguous_results():
    malformed = Mock()
    malformed.mappings.return_value.one_or_none.return_value = list(ROW.items())
    for result in (rows(), rows(PAIR), rows(ROW, ROW), malformed):
        assert read(Sessions(result)) is None


def test_rechecks_binding_and_distinguishes_issuers():
    other = dict(ROW, issuer=tokens.SECOND, principal="B", identity_principal="B")
    sessions = Sessions(rows(ROW), rows(other), rows())
    reader = PostgresBindingReader(sessions)

    async def scenario():
        assert await reader(**PAIR) == BINDING
        assert (await reader(tokens.SECOND, BINDING.subject)).principal == "B"
        assert await reader(**PAIR) is None

    asyncio.run(scenario())
    assert sessions.events == ["open", "begin", "commit", "close"] * 3


@pytest.mark.parametrize("cancel", [False, True])
def test_timeout_or_cancellation_closes_session(cancel):
    async def scenario():
        started = asyncio.Event()

        async def block(*args):
            started.set()
            await asyncio.Event().wait()

        sessions = Sessions()
        sessions.execute.side_effect = block
        timeout = asyncio.timeout
        with patch(
            "asyncio.timeout", side_effect=lambda seconds: timeout(5 if cancel else 0)
        ) as deadline:
            task = asyncio.create_task(PostgresBindingReader(sessions)(**PAIR))
            await asyncio.wait_for(started.wait(), 1)
            if cancel:
                task.cancel()
            with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
                await task
            deadline.assert_called_once_with(5)
        sessions.execute.assert_awaited_once()
        assert sessions.events == ["open", "begin", "rollback", "close"]

    asyncio.run(scenario())


def application(key, sessions, grants=None):
    auth = AuthenticationService(tokens.verifier(key), PostgresBindingReader(sessions))
    dependency = require_identity(auth)
    app = FastAPI()

    @app.post("/synthetic")
    async def protected(identity: EstablishedIdentity = Depends(dependency)):
        assert identity == EstablishedIdentity(principal=BINDING.principal)
        if grants is not None:
            policy = {"viewer": frozenset({Tool.PROFILE})}
            service = AuthorizationService(PostgresSnapshotReader(grants), policy)
            decision = await service.authorize(
                identity, selectors={"organization": "East", "patient": "Demo"}
            )
            if decision is Failure.DENIED:
                raise HTTPException(403, "Forbidden")
            assert decision.permissions == policy["viewer"]
        return {"accepted": True}

    return ASGITransport(app=app)


async def post(transport, *values, **kwargs):
    # Direct in-process transport avoids client logging of synthetic query strings.
    request = Request(
        "POST",
        "https://test.invalid/synthetic",
        headers=[("Authorization", value) for value in values],
        **kwargs,
    )
    response = await transport.handle_async_request(request)
    await response.aread()
    await response.aclose()
    return response


def denied(response):
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "Authentication required"}


def test_signed_header_and_separate_patient_authorization(key, claims):
    sessions = Sessions(rows(ROW), rows(ROW), rows())
    grants = Sessions(
        rows(),
        rows(
            dict(
                principal="local-A",
                organization="East",
                patient="Demo",
                role_name="viewer",
                identity_active=True,
                membership_active=True,
                owner_active=True,
                grant_active=True,
                organization_active=True,
            )
        ),
    )
    transport = application(key, sessions, grants)
    credential = "bEaReR " + tokens.signed(key, claims)

    async def scenario():
        assert (await post(transport, credential)).status_code == 403
        response = await post(transport, credential)
        assert response.status_code == 200 and response.json() == {"accepted": True}
        denied(await post(transport, credential))

    asyncio.run(scenario())
    assert sessions.execute.await_count == 3
    assert grants.execute.await_count == 2
    assert grants.execute.await_args.args[1] == dict(
        principal="local-A", organization="East", patient="Demo"
    )


def test_only_one_unambiguous_header(key, claims, caplog):
    caplog.set_level(logging.DEBUG)
    sessions = Sessions()
    transport = application(key, sessions)
    token = tokens.signed(key, claims)
    bearer = "Bearer " + token

    async def scenario():
        for values in [
            (),
            ("",),
            ("Bearer",),
            ("Bearer ",),
            ("Basic " + token,),
            (token,),
            ("Bearer\t" + token,),
            ("Bearer  " + token,),
            (" " + bearer,),
            (bearer + " ",),
            (bearer + "\n",),
            (bearer, bearer),
            (bearer, "Basic a"),
            ("", bearer),
            (bearer + ", " + bearer,),
            (bearer + " " + token,),
            ("Bearer a.b.c",),
            ("Bearer " + "a" * 8193 + ".b.c",),
            ("Bearer " + tokens.signed(key, dict(claims, role="admin")),),
        ]:
            denied(await post(transport, *values))
        denied(await post(transport, params={"access_token": token}))
        denied(await post(transport, json={"access_token": token}))
        denied(await post(transport, data={"access_token": token}))

    asyncio.run(scenario())
    assert sessions.events == []
    assert token not in caplog.text


@pytest.mark.parametrize("error", [SQLAlchemyError, TimeoutError, ConnectionError])
def test_database_failure_is_generic_and_never_retried(key, claims, caplog, error):
    token = tokens.signed(key, claims)
    sessions = Sessions(error("private " + token))
    response = asyncio.run(post(application(key, sessions), "Bearer " + token))
    assert response.status_code == 503
    assert response.json() == {"detail": "Authentication unavailable"}
    assert "www-authenticate" not in response.headers
    for private in (
        token,
        "private",
        BINDING.issuer,
        BINDING.subject,
        BINDING.principal,
    ):
        assert private not in caplog.text + response.text + str(response.headers)
    sessions.execute.assert_awaited_once()
    assert sessions.events == ["open", "begin", "rollback", "close"]


def test_commit_failure_does_not_authenticate(key, claims):
    class FailedCommit(Sessions):
        @asynccontextmanager
        async def begin(self):
            yield
            raise SQLAlchemyError("private")

    sessions = FailedCommit(rows(ROW))
    response = asyncio.run(
        post(application(key, sessions), "Bearer " + tokens.signed(key, claims))
    )
    assert response.status_code == 503
    assert sessions.events == ["open", "close"]


def test_request_cancellation_propagates_before_authorization(key, claims):
    async def scenario():
        started = asyncio.Event()

        async def block(*args):
            started.set()
            await asyncio.Event().wait()

        sessions, grants = Sessions(), Sessions()
        sessions.execute.side_effect = block
        transport = application(key, sessions, grants)
        task = asyncio.create_task(
            post(transport, "Bearer " + tokens.signed(key, claims))
        )
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert sessions.events == ["open", "begin", "rollback", "close"]
        assert grants.events == []

    asyncio.run(scenario())
