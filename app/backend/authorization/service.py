"""Derive a Phase 11 Scope from trusted facts, never from caller claims."""

import asyncio
from collections.abc import Mapping
from types import MappingProxyType

from pydantic import TypeAdapter, ValidationError

from app.backend.orchestration.contracts import Scope, Tool

from .contracts import (
    AuthorizationSnapshot,
    EstablishedIdentity,
    Failure,
    Identifier,
    Selection,
    SnapshotReader,
)


class AuthorizationService:
    def __init__(
        self, read_snapshot: SnapshotReader, role_tools: Mapping[str, frozenset[Tool]]
    ):
        # Snapshot trusted configuration too. Never infer grants from Tool enumeration.
        policy = TypeAdapter(dict[Identifier, frozenset[Tool]]).validate_python(
            dict(role_tools), strict=True
        )
        self._policy = MappingProxyType(policy)
        self._read_snapshot = read_snapshot

    async def authorize(
        self,
        identity: EstablishedIdentity | None,
        *,
        selectors: dict[str, object],
    ) -> Scope | Failure:
        """Only a returned Scope permits downstream execution."""
        if type(identity) is not EstablishedIdentity or type(selectors) is not dict:
            return Failure.DENIED
        try:
            subject = EstablishedIdentity.model_validate(identity)
            target = Selection.model_validate(selectors)
        except ValidationError:
            return Failure.DENIED

        task = asyncio.current_task()
        if task.cancelling():
            raise asyncio.CancelledError
        try:
            facts = await self._read_snapshot(subject, target)
        except Exception:
            if task.cancelling():
                raise asyncio.CancelledError from None
            return Failure.DEPENDENCY_FAILURE
        # A reader may catch cancellation and return a stale snapshot.
        if task.cancelling():
            raise asyncio.CancelledError

        if type(facts) is not AuthorizationSnapshot:
            return Failure.DENIED
        try:
            snapshot = AuthorizationSnapshot.model_validate(facts)
        except ValidationError:
            return Failure.DENIED

        account, member, grant = snapshot.identity, snapshot.membership, snapshot.grant
        if not (
            account.active
            and member.active
            and grant.active
            and account.principal == subject.principal
            and member.principal == subject.principal
            and grant.principal == subject.principal
            and member.organization == target.organization
            and grant.organization == target.organization
            and grant.patient == target.patient
        ):
            return Failure.DENIED

        permissions = self._policy.get(member.role)
        if not permissions:
            return Failure.DENIED
        return Scope(
            principal=account.principal,
            organization=member.organization,
            patient=grant.patient,
            permissions=permissions,
        )
