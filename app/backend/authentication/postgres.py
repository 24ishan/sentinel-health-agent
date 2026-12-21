"""Resolve a verified external subject in one authoritative statement snapshot."""

import asyncio
import re
from collections.abc import Mapping

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.backend.authorization.contracts import Identifier

from .service import IdentityBinding
from .tokens import _identifier

_ISSUER = re.compile(r"https://[^/:@?#][^/@?#]*(/[^?#]*)?", re.IGNORECASE)
_READ = text("""
    SELECT b.issuer, b.subject, b.principal, b.active,
           i.principal AS identity_principal, i.active AS identity_active
    FROM public.auth_identity_bindings AS b
    JOIN public.auth_identities AS i ON i.principal = b.principal
    WHERE b.issuer = :issuer AND b.subject = :subject
      AND b.active AND i.active
""")


class _Row(IdentityBinding):
    identity_principal: Identifier
    identity_active: bool


class PostgresBindingReader:
    """The caller owns the engine and factory. Each lookup owns its fresh session."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self._sessions = sessions

    async def __call__(self, issuer: str, subject: str) -> IdentityBinding | None:
        if (
            not _identifier(issuer)
            or not _identifier(subject)
            or not _ISSUER.fullmatch(issuer)
            or "\\" in issuer
        ):
            return None

        async with asyncio.timeout(5), self._sessions() as session, session.begin():
            await session.connection(
                execution_options={"isolation_level": "READ COMMITTED"}
            )
            result = await session.execute(
                _READ, {"issuer": issuer, "subject": subject}
            )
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
        if (
            not row.active
            or not row.identity_active
            or row.issuer != issuer
            or row.subject != subject
            or row.principal != row.identity_principal
        ):
            return None
        return IdentityBinding(
            issuer=issuer, subject=subject, principal=row.principal, active=True
        )
