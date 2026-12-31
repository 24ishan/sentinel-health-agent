"""Trusted synthetic fixture setup only. Never registered as a route."""

import time
from uuid import uuid4

from sqlalchemy import text

from tests.unit import test_authentication as tokens
from app.backend import staff_onboarding as staff


async def bootstrap(sessions):
    params = dict(
        organization=staff.ORGANIZATION,
        principal=staff.ADMIN,
        issuer=staff.ISSUER,
        subject=staff.ADMIN_SUBJECT,
    )
    async with sessions.begin() as session:
        for sql in (
            "INSERT INTO public.auth_organizations (organization, active) VALUES (:organization,true)",
            "INSERT INTO public.auth_identities (principal, active) VALUES (:principal,true)",
            """INSERT INTO public.auth_memberships (organization, principal, role_name, active)
               VALUES (:organization,:principal,'administrator',true)""",
            """INSERT INTO public.auth_identity_bindings (issuer, subject, principal, active)
               VALUES (:issuer,:subject,:principal,true)""",
        ):
            await session.execute(text(sql), params)


def credential(key, subject=staff.ADMIN_SUBJECT, **extra):
    now = int(time.time())
    claims = dict(
        iss=staff.ISSUER,
        aud=tokens.AUD,
        sub=subject,
        client_id=tokens.CLIENT,
        iat=now,
        exp=now + 600,
        jti=uuid4().hex,
    )
    return tokens.signed(key, claims | extra)


def verifier(key):
    return tokens.verifier(key, issuer=staff.ISSUER)
