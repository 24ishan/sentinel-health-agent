"""Rehearse the request schedule with synthetic SQLAlchemy results only."""

import asyncio
import logging
from unittest.mock import Mock

from test_authorization_reader import Sessions, rows
from tests.security_scenario import (
    AMBIGUOUS,
    EVIDENCE,
    EXPECTED,
    TARGET,
    UNSUPPORTED,
    exercise,
)
from tests.unit import test_authentication as tokens

key = tokens.key
claims = tokens.claims


def test_security_schedule(key, claims, caplog, capsys):
    pair = (claims["iss"], claims["sub"])
    principal = EXPECTED.principal
    binding = dict(
        issuer=pair[0],
        subject=pair[1],
        principal=principal,
        active=True,
        identity_principal=principal,
        identity_active=True,
    )
    grant = dict(
        **TARGET,
        principal=principal,
        role_name="viewer",
        identity_active=True,
        membership_active=True,
        organization_active=True,
        owner_active=True,
        grant_active=True,
    )
    # Per-request SQL results in order. Bad signatures and the injected session
    # acquisition failure never execute the corresponding SELECT.
    sessions = Sessions(
        rows(),  # initially inactive
        rows(binding),
        rows(grant),  # allowed
        rows(binding),
        rows(grant),  # unsupported output
        rows(binding),
        rows(grant),  # ambiguous output
        rows(),  # unbound
        rows(binding),
        rows(),  # no grant
        rows(binding),
        rows(),  # other organization
        rows(binding),
        rows(grant),  # forbidden tool
        rows(binding),  # unavailable
        rows(),  # revoked
        rows(binding),
        rows(grant),  # restored
        rows(binding),
        rows(),  # grant revoked
    )
    set_binding, revoke = Mock(), Mock()
    caplog.set_level(logging.INFO)
    asyncio.run(exercise(key, claims, pair, sessions, set_binding, revoke))
    assert [c.args for c in set_binding.call_args_list] == [(True,), (False,), (True,)]
    revoke.assert_called_once_with()
    assert sessions.events == ["open", "begin", "commit", "close"] * 20
    params = [c.args[1] for c in sessions.execute.await_args_list]
    assert [p["subject"] for p in params if "subject" in p] == [
        *([pair[1]] * 4),
        "unbound",
        *([pair[1]] * 7),
    ]
    assert [p["patient"] for p in params if "patient" in p] == [
        "Alpha",
        "Alpha",
        "Alpha",
        "Gamma",
        "Beta",
        "Alpha",
        "Alpha",
        "Alpha",
    ]
    output = capsys.readouterr()
    expected = [
        "inactive: HTTP 401, agent=0, executor=0",
        "allowed: HTTP 200, agent=1, executor=1",
        "unsupported-output: HTTP 502, agent=1, executor=1",
        "ambiguous-output: HTTP 502, agent=1, executor=1",
        "bad-signature: HTTP 401, agent=0, executor=0",
        "unbound: HTTP 401, agent=0, executor=0",
        "no-grant: HTTP 403, agent=0, executor=0",
        "other-organization: HTTP 403, agent=0, executor=0",
        "forbidden-tool: HTTP 403, agent=1, executor=0",
        "unavailable: HTTP 503, agent=0, executor=0",
        "binding-revoked: HTTP 401, agent=0, executor=0",
        "binding-restored: HTTP 200, agent=1, executor=1",
        "grant-revoked: HTTP 403, agent=0, executor=0",
    ]
    if output.out.splitlines() != expected:
        raise AssertionError("Unexpected security report")
    combined = output.out + output.err + caplog.text
    for marker in (
        *pair,
        principal,
        "Alpha",
        "Gamma",
        "Beta",
        "Bearer ",
        "eyJ",
        "private",
        EVIDENCE,
        UNSUPPORTED,
        AMBIGUOUS,
    ):
        if marker in combined:
            raise AssertionError("Sensitive data in verification output")
