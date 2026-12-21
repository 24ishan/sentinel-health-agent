"""Inputs to one authorization decision. All identifiers compare exactly."""

from collections.abc import Awaitable, Callable
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


Identifier = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[^\s\p{C}]+$")
]


class _Record(BaseModel):
    model_config = ConfigDict(
        strict=True, frozen=True, extra="forbid", revalidate_instances="always"
    )


class EstablishedIdentity(_Record):
    """Supplied only by the trusted host, never parsed from a request."""

    principal: Identifier


class Selection(_Record):
    organization: Identifier
    patient: Identifier


class IdentityFact(_Record):
    principal: Identifier
    active: bool


class Membership(_Record):
    principal: Identifier
    organization: Identifier
    role: Identifier
    active: bool


class PatientGrant(_Record):
    principal: Identifier
    organization: Identifier
    patient: Identifier
    active: bool


class AuthorizationSnapshot(_Record):
    identity: IdentityFact
    membership: Membership
    grant: PatientGrant


# Return None for absent facts. Raise on dependency failure.
SnapshotReader = Callable[
    [EstablishedIdentity, Selection], Awaitable[AuthorizationSnapshot | None]
]


class Failure(Enum):
    DENIED = "denied"
    DEPENDENCY_FAILURE = "dependency_failure"
