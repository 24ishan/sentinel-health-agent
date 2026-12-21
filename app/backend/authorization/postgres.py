"""One authorization decision per fresh PostgreSQL statement snapshot."""

import asyncio
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .contracts import (
    AuthorizationSnapshot,
    EstablishedIdentity,
    Identifier,
    IdentityFact,
    Membership,
    PatientGrant,
    Selection,
)

_READ = text("""
    SELECT i.principal, o.organization, p.patient, m.role_name,
           i.active AS identity_active, o.active AS organization_active,
           m.active AS membership_active, p.active AS owner_active,
           g.active AS grant_active
    FROM public.auth_patient_grants AS g
    JOIN public.auth_memberships AS m
      ON m.organization = g.organization AND m.principal = g.principal
    JOIN public.auth_patient_owners AS p
      ON p.organization = g.organization AND p.patient = g.patient
    JOIN public.auth_identities AS i ON i.principal = m.principal
    JOIN public.auth_organizations AS o ON o.organization = m.organization
    WHERE g.principal = :principal AND g.organization = :organization
      AND g.patient = :patient
      AND i.active AND o.active AND m.active AND p.active AND g.active
""")


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    principal: Identifier
    organization: Identifier
    patient: Identifier
    role_name: Identifier
    identity_active: bool
    organization_active: bool
    membership_active: bool
    owner_active: bool
    grant_active: bool


class PostgresSnapshotReader:
    """The host owns the factory and engine. Each call owns only its new session."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self._sessions = sessions

    async def __call__(
        self, identity: EstablishedIdentity, selection: Selection
    ) -> AuthorizationSnapshot | None:
        params = {
            "principal": identity.principal,
            "organization": selection.organization,
            "patient": selection.patient,
        }
        async with asyncio.timeout(5), self._sessions() as session, session.begin():
            await session.connection(
                execution_options={"isolation_level": "READ COMMITTED"}
            )
            result = await session.execute(_READ, params)
            try:
                record = result.mappings().one_or_none()
            except MultipleResultsFound:
                return None

        if not isinstance(record, Mapping):
            return None
        try:
            row = _Row.model_validate(dict(record))
        except ValidationError:
            return None

        if not (
            row.identity_active
            and row.organization_active
            and row.membership_active
            and row.owner_active
            and row.grant_active
            and row.principal == identity.principal
            and row.organization == selection.organization
            and row.patient == selection.patient
        ):
            return None

        return AuthorizationSnapshot(
            identity=IdentityFact(principal=row.principal, active=row.identity_active),
            membership=Membership(
                principal=row.principal,
                organization=row.organization,
                role=row.role_name,
                active=row.membership_active,
            ),
            grant=PatientGrant(
                principal=row.principal,
                organization=row.organization,
                patient=row.patient,
                active=row.grant_active,
            ),
        )
