"""Opt-in FastAPI dependency. No application imports or route registration."""

import re

from fastapi import HTTPException, Request

from app.backend.authorization.contracts import EstablishedIdentity, Failure

from .service import AuthenticationService
from .tokens import MAX_TOKEN

_BEARER = re.compile(rb"Bearer ([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)", re.I)


def require_identity(service: AuthenticationService):
    """Build a dependency bound to host configuration, without request model fields."""

    async def dependency(request: Request) -> EstablishedIdentity:
        # Inspect the original ASGI fields before any first-value or comma folding.
        values = [
            value
            for name, value in request.scope.get("headers", ())
            if name.lower() == b"authorization"
        ]
        if len(values) == 1 and len(values[0]) <= MAX_TOKEN + len(b"Bearer "):
            match = _BEARER.fullmatch(values[0])
            if match:
                result = await service.authenticate(match[1].decode("ascii"))
                if type(result) is EstablishedIdentity:
                    return result
                if result is Failure.DEPENDENCY_FAILURE:
                    raise HTTPException(503, "Authentication unavailable")
        raise HTTPException(
            401, "Authentication required", headers={"WWW-Authenticate": "Bearer"}
        )

    return dependency
