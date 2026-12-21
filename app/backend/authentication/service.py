"""Resolve verified external subjects to existing local identities only."""

import asyncio
import time
from collections.abc import Awaitable, Callable

from pydantic import BaseModel, ConfigDict, ValidationError

from app.backend.authorization.contracts import EstablishedIdentity, Failure, Identifier

from .tokens import AccessTokenVerifier


class IdentityBinding(BaseModel):
    model_config = ConfigDict(
        strict=True, frozen=True, extra="forbid", revalidate_instances="always"
    )
    issuer: str
    subject: str
    principal: Identifier
    active: bool


BindingReader = Callable[[str, str], Awaitable[IdentityBinding | None]]


class AuthenticationService:
    def __init__(self, verifier: AccessTokenVerifier, read_binding: BindingReader):
        self._verifier = verifier
        self._read_binding = read_binding

    async def authenticate(self, token: str) -> EstablishedIdentity | Failure:
        task = asyncio.current_task()
        if task.cancelling():
            raise asyncio.CancelledError
        try:
            verified = self._verifier.verify(token)
            if verified is None:
                return Failure.DENIED
            binding = await self._read_binding(verified.issuer, verified.subject)
        except Exception:
            if task.cancelling():
                raise asyncio.CancelledError from None
            return Failure.DEPENDENCY_FAILURE
        if task.cancelling():
            raise asyncio.CancelledError

        if type(binding) is not IdentityBinding:
            return Failure.DENIED
        try:
            binding = IdentityBinding.model_validate(binding)
        except ValidationError:
            return Failure.DENIED
        if (
            not binding.active
            or binding.issuer != verified.issuer
            or binding.subject != verified.subject
            or time.time() >= verified.expires_at
        ):
            return Failure.DENIED
        return EstablishedIdentity(principal=binding.principal)
