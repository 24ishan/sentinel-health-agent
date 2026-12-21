"""Offline resource-server tests. All keys are ephemeral, all subjects fictional."""

import asyncio
import base64
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy.ext.asyncio import AsyncSession

with patch("dotenv.load_dotenv"):
    from app.backend.authentication.service import (
        AuthenticationService,
        IdentityBinding,
    )
    from app.backend.authentication.tokens import AccessTokenVerifier, MAX_TOKEN
    from app.backend.authorization.contracts import (
        EstablishedIdentity,
        Failure,
    )
    from app.backend.authorization.postgres import PostgresSnapshotReader
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.contracts import Scope, Tool


ISSUER = "https://issuer.invalid/tenant"
SECOND = "https://second.invalid"
AUD = "urn:sentinel:demo"
CLIENT = "demo-client"
HEADER = {"alg": "RS256", "typ": "at+jwt", "kid": "primary"}
BINDING = IdentityBinding(
    issuer=ISSUER, subject="external-A", principal="local-A", active=True
)


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def claims():
    now = int(time.time())
    return dict(
        iss=ISSUER,
        aud=AUD,
        sub=BINDING.subject,
        client_id=CLIENT,
        iat=now - 30,
        exp=now + 300,
        jti="fictional-id",
    )


def verifier(key, **changes):
    config = dict(
        issuer=ISSUER,
        audience=AUD,
        clients=frozenset({CLIENT}),
        keys={"primary": key.public_key()},
    )
    return AccessTokenVerifier(**{**config, **changes})


def segment(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def signed(key, claims, header=HEADER):
    # Sign the exact bytes so invalid or duplicate JSON fields survive serialization.
    def raw(value):
        return value if isinstance(value, bytes) else json.dumps(value).encode()

    body = segment(raw(header)) + b"." + segment(raw(claims))
    signature = key.sign(body, padding.PKCS1v15(), hashes.SHA256())
    return (body + b"." + segment(signature)).decode()


def denied(key, token):
    lookup = AsyncMock(return_value=BINDING)
    service = AuthenticationService(verifier(key), lookup)
    assert asyncio.run(service.authenticate(token)) is Failure.DENIED
    lookup.assert_not_awaited()


@pytest.mark.parametrize("typ", ["at+jwt", "at+JWT", "application/at+jwt"])
def test_signed_access_token(key, claims, typ):
    lookup = AsyncMock(return_value=BINDING)
    service = AuthenticationService(verifier(key), lookup)
    token = jwt.encode(
        dict(claims, nbf=claims["iat"]),
        key,
        algorithm="RS256",
        headers={"typ": typ, "kid": "primary"},
    )
    assert asyncio.run(service.authenticate(token)) == EstablishedIdentity(
        principal="local-A"
    )
    lookup.assert_awaited_once_with(ISSUER, "external-A")


def test_signature_algorithm_and_key_isolation(key, claims):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    denied(key, signed(other, claims))
    denied(
        key,
        jwt.encode(
            claims, key, algorithm="PS256", headers={"kid": "primary", "typ": "at+jwt"}
        ),
    )
    denied(
        key,
        jwt.encode(
            claims,
            b"test-only" * 6,
            algorithm="HS256",
            headers={"kid": "primary", "typ": "at+jwt"},
        ),
    )
    denied(
        key,
        jwt.encode(
            claims, None, algorithm="none", headers={"kid": "primary", "typ": "at+jwt"}
        ),
    )


@pytest.mark.parametrize("field", ["alg", "kid", "typ"])
def test_missing_header(key, claims, field):
    denied(key, signed(key, claims, {k: v for k, v in HEADER.items() if k != field}))


@pytest.mark.parametrize(
    "change",
    [
        {"alg": "none"},
        {"alg": "rs256"},
        {"kid": "unknown"},
        {"kid": 1},
        {"kid": []},
        {"typ": "JWT"},
        {"typ": "id_token"},
        {"typ": None},
        {"typ": "at+jwt "},
        {"jku": "https://untrusted.invalid/jwks"},
        {"x5u": "https://untrusted.invalid/key"},
        {"jwk": {}},
        {"x5c": []},
        {"crit": ["extra"]},
        {"b64": False},
    ],
)
def test_reject_other_token_types_and_key_sources(key, claims, change):
    denied(key, signed(key, claims, {**HEADER, **change}))


@pytest.mark.parametrize(
    "field", ["iss", "aud", "sub", "client_id", "exp", "iat", "jti"]
)
def test_required_claims(key, claims, field):
    del claims[field]
    denied(key, signed(key, claims))


@pytest.mark.parametrize(
    "change",
    [
        {"iss": SECOND},
        {"iss": ISSUER + "/"},
        {"iss": None},
        {"aud": CLIENT},
        {"aud": [AUD]},
        {"aud": [AUD, "other"]},
        {"client_id": "OTHER"},
        {"client_id": [CLIENT]},
        {"sub": ""},
        {"sub": None},
        {"sub": 123},
        {"sub": " a"},
        {"sub": "x" * 257},
        {"jti": ""},
        {"jti": True},
        {"iat": "1"},
        {"iat": True},
        {"exp": None},
        {"nbf": False},
        {"nbf": None},
        {"iat": 1.5},
        {"exp": 1e30},
        {"nbf": "0"},
        {"principal": "other"},
        {"email": "demo@example.invalid"},
        {"role": "admin"},
        {"roles": ["admin"]},
        {"permissions": [Tool.HISTORY.value]},
        {"patient": "other"},
        {"patient_id": "other"},
        {"organization": "other"},
        {"scope": "read:all"},
        {"token_use": "id"},
    ],
)
def test_claim_types_and_no_overrides(key, claims, change):
    denied(key, signed(key, {**claims, **change}))


@pytest.mark.parametrize(
    "changes",
    [
        {"exp": -1},
        {"exp": 0},
        {"iat": 60},
        {"nbf": 60},
        {"nbf": -40},
        {"nbf": 310},
        {"exp": -31},
        {"exp": 901},
    ],
)
def test_time_boundaries(key, claims, changes):
    now = int(time.time())
    claims.update({k: now + offset for k, offset in changes.items()})
    denied(key, signed(key, claims))


def test_ambiguous_and_noncanonical_input(key, claims):
    header = json.dumps(HEADER).encode()
    payload = json.dumps(claims).encode()
    denied(key, signed(key, claims, b'{"kid":"other",' + header[1:]))
    denied(key, signed(key, rb'{"\u0073ub":"other",' + payload[1:]))
    denied(key, signed(key, b'{"aud":"other",' + payload[1:]))
    denied(key, signed(key, claims, []))
    denied(key, signed(key, b"[" * 1200 + b"]" * 1200))
    denied(key, signed(key, b"\xff"))
    valid = signed(key, claims)
    for token in [
        None,
        valid.encode(),
        "",
        "a.b.c",
        valid + ".",
        valid + "=",
        valid + "\n",
        "Bearer " + valid,
        " " + valid,
        valid + "," + valid,
        "x" * (MAX_TOKEN + 1),
    ]:
        denied(key, token)


def test_oversized_signed_access_token(key, claims):
    token = signed(key, b" " * 6100 + json.dumps(claims).encode())
    assert len(token) > MAX_TOKEN
    denied(key, token)


def test_configuration_and_key_snapshot(key, claims):
    ring = {"primary": key.public_key()}
    check = verifier(key, keys=ring)
    ring.clear()
    assert check.verify(signed(key, claims)) is not None
    weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    for change in [
        dict(keys={}),
        dict(keys={"primary": key}),
        dict(keys={"primary": weak.public_key()}),
        dict(keys={"url/path": key.public_key()}),
        dict(clients=frozenset()),
        dict(clients=CLIENT),
        dict(audience=CLIENT),
        dict(audience=""),
        dict(issuer="http://issuer.invalid"),
        dict(issuer="https://example.invalid?x"),
    ]:
        with pytest.raises(ValueError):
            verifier(key, **change)


@pytest.mark.parametrize(
    "binding",
    [
        None,
        BINDING.model_dump(),
        BINDING.model_copy(update={"active": False}),
        BINDING.model_copy(update={"issuer": SECOND}),
        BINDING.model_copy(update={"subject": "other"}),
        BINDING.model_copy(update={"principal": ""}),
        BINDING.model_copy(update={"active": 1}),
    ],
)
def test_missing_inactive_or_inconsistent_binding(key, claims, binding):
    service = AuthenticationService(verifier(key), AsyncMock(return_value=binding))
    assert asyncio.run(service.authenticate(signed(key, claims))) is Failure.DENIED


def test_same_subject_distinct_issuers(key, claims):
    other = BINDING.model_copy(update={"issuer": SECOND, "principal": "local-B"})

    async def read(issuer, subject):
        return {(b.issuer, b.subject): b for b in (BINDING, other)}.get(
            (issuer, subject)
        )

    for binding in (BINDING, other):
        service = AuthenticationService(verifier(key, issuer=binding.issuer), read)
        token = signed(key, dict(claims, iss=binding.issuer))
        assert asyncio.run(service.authenticate(token)).principal == binding.principal


def test_expiry_during_binding_resolution(key, claims, monkeypatch):
    async def late(*args):
        monkeypatch.setattr(time, "time", lambda: claims["exp"])
        return BINDING

    service = AuthenticationService(verifier(key), late)
    assert asyncio.run(service.authenticate(signed(key, claims))) is Failure.DENIED


def test_provider_failure_redacted(key, claims, caplog):
    token = signed(key, claims)
    lookup = AsyncMock(side_effect=RuntimeError("private " + token))
    decision = asyncio.run(
        AuthenticationService(verifier(key), lookup).authenticate(token)
    )
    assert decision is Failure.DEPENDENCY_FAILURE
    for detail in ("private", token, claims["sub"], ISSUER):
        assert detail not in repr(decision) + caplog.text
    lookup.assert_awaited_once()


@pytest.mark.parametrize("mode", ["propagate", "suppress", "replace"])
def test_cancel(key, claims, mode):
    async def scenario():
        started = asyncio.Event()

        async def read(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if mode == "suppress":
                    return BINDING
                if mode == "replace":
                    raise RuntimeError("private")
                raise

        service = AuthenticationService(verifier(key), read)
        task = asyncio.create_task(service.authenticate(signed(key, claims)))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_authentication_does_not_grant_patient_access(key, claims):
    async def scenario():
        auth = AuthenticationService(verifier(key), AsyncMock(return_value=BINDING))
        identity = await auth.authenticate(signed(key, claims))
        assert identity == EstablishedIdentity(principal="local-A")
        target = dict(organization="org", patient="patient")
        record = dict(
            principal="local-A",
            **target,
            role_name="reader",
            identity_active=True,
            organization_active=True,
            membership_active=True,
            owner_active=True,
            grant_active=True,
        )
        sessions = MagicMock()
        session = MagicMock(spec=AsyncSession)
        sessions.return_value.__aenter__.return_value = session
        result = MagicMock()
        result.mappings.return_value.one_or_none.side_effect = [None, record, record]
        session.execute.return_value = result
        policy = {"reader": frozenset({Tool.PROFILE})}
        service = AuthorizationService(PostgresSnapshotReader(sessions), policy)
        assert await service.authorize(identity, selectors=target) is Failure.DENIED
        assert (
            await service.authorize(identity, selectors=dict(target, patient="other"))
            is Failure.DENIED
        )
        assert await service.authorize(identity, selectors=target) == Scope(
            principal="local-A", **target, permissions=policy["reader"]
        )
        assert session.execute.await_args.args[1] == dict(principal="local-A", **target)

    asyncio.run(scenario())
