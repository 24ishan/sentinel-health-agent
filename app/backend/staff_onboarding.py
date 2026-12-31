"""Standalone synthetic staff writer. No application routes, engine or bootstrap."""

import asyncio
import json
from types import MappingProxyType

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.backend.authentication.http import require_identity
from app.backend.authentication.service import AuthenticationService, IdentityBinding
from app.backend.authentication.tokens import AccessTokenVerifier
from app.backend.authorization.contracts import EstablishedIdentity, Identifier

ISSUER = "https://staff.invalid/demo"
ORGANIZATION = "Training"
ADMIN = "TrainingAdmin"
ADMIN_SUBJECT = "demo-administrator"
STAFF = MappingProxyType({"staff-one": "TrainingOne", "staff-two": "TrainingTwo"})
ROLES = ("viewer", "monitor")


class Enrollment(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    organization: Identifier
    subject: Identifier
    role: Identifier


# A separate session-owning PostgresBindingReader would release these locks
# before the role decision. Hold all four rows through the final insert.
_BINDING = text("""
    SELECT b.issuer, b.subject, b.principal, b.active
    FROM public.auth_identity_bindings b
    JOIN public.auth_identities i ON i.principal = b.principal
    WHERE b.issuer = :issuer AND b.subject = :subject AND b.active AND i.active
    FOR SHARE OF b, i
""")
_ADMIN = text("""
    SELECT m.principal
    FROM public.auth_memberships m
    JOIN public.auth_organizations o ON o.organization = m.organization
    WHERE m.organization = :organization AND m.principal = :principal
      AND m.role_name = 'administrator' AND m.active AND o.active
    FOR SHARE OF m, o
""")
_INSERTS = (
    text(
        "INSERT INTO public.auth_identities (principal, active) VALUES (:principal, true)"
    ),
    text("""INSERT INTO public.auth_memberships (organization, principal, role_name, active)
            VALUES (:organization, :principal, :role, true)"""),
    text("""INSERT INTO public.auth_identity_bindings (issuer, subject, principal, active)
            VALUES (:issuer, :subject, :principal, true)"""),
)


async def authenticate(
    request: Request, session: AsyncSession, verifier: AccessTokenVerifier
) -> EstablishedIdentity:
    async def locked_binding(issuer, subject):
        if issuer != ISSUER:
            return None
        result = await session.execute(_BINDING, {"issuer": issuer, "subject": subject})
        row = result.mappings().one_or_none()
        if row is None:
            return None
        binding = IdentityBinding.model_validate(dict(row))
        # A reserved alias for the admin is never an alternate admin credential.
        expected = ADMIN if subject == ADMIN_SUBJECT else STAFF.get(subject)
        return binding if binding.principal == expected else None

    service = AuthenticationService(verifier, locked_binding)
    return await require_identity(service)(request)


async def _provision(session, actor: EstablishedIdentity, target: Enrollment):
    if actor.principal != ADMIN or target.organization != ORGANIZATION:
        raise HTTPException(403)
    admin = await session.scalar(
        _ADMIN, {"principal": actor.principal, "organization": target.organization}
    )
    if (
        admin != actor.principal
        or target.subject not in STAFF
        or target.role not in ROLES
    ):
        raise HTTPException(403)

    params = dict(target.model_dump(), issuer=ISSUER, principal=STAFF[target.subject])
    for statement in _INSERTS:
        await session.execute(statement, params)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def create_api(
    sessions: async_sessionmaker[AsyncSession], verifier: AccessTokenVerifier
):
    api = FastAPI(openapi_url=None)

    @api.post("/staff")
    async def enroll(request: Request):
        try:
            async with asyncio.timeout(5):
                body = bytearray()
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 1024:
                        return Response(status_code=413)
                    body.extend(chunk)
                async with sessions.begin() as session:
                    actor = await authenticate(request, session, verifier)
                    if (
                        request.headers.getlist("content-type") != ["application/json"]
                        or request.scope["query_string"]
                    ):
                        raise HTTPException(400)
                    try:
                        target = Enrollment.model_validate(
                            json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
                        )
                    except (ValueError, RecursionError):
                        raise HTTPException(422) from None
                    await _provision(session, actor, target)
        except HTTPException as exc:
            return Response(status_code=exc.status_code, headers=exc.headers)
        except IntegrityError as exc:
            # Unique violations include permanently reserved inactive bindings.
            return Response(
                status_code=409
                if getattr(exc.orig, "sqlstate", None) == "23505"
                else 503
            )
        except Exception:
            return Response(status_code=503)
        return Response(status_code=201)

    return api
