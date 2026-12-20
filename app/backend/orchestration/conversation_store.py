"""Short PostgreSQL transactions. The host owns the engine and session factory."""

import asyncio
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .contracts import Scope, Status
from .sessions import LEASE_SECONDS, Checkpoint, Lease, SessionError, check_access

_OWNER = """
    id = :id AND active AND organization = :organization
    AND principal = :principal AND patient = :patient
    AND permissions = CAST(:permissions AS text[])
"""
_FENCE = (
    _OWNER
    + """
    AND generation = :generation AND lease_token = :token
    AND lease_expires_at > clock_timestamp()
"""
)
_READ = (
    "SELECT completed_generation, history FROM public.agent_conversations WHERE "
    + _OWNER
)
_UNLOCK = "lease_token = NULL, lease_expires_at = NULL"


def _params(scope: Scope, handle: str) -> dict:
    check_access(scope, handle)
    return dict(
        id=UUID(handle),
        organization=scope.organization,
        principal=scope.principal,
        patient=scope.patient,
        permissions=sorted(t.value for t in scope.permissions),
    )


class ConversationStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self._sessions = sessions

    @asynccontextmanager
    async def _transaction(self, *, cleanup: bool = False):
        # A fenced release may run while unwinding caller cancellation.
        task = asyncio.current_task()
        baseline = task.cancelling() if cleanup else 0
        try:
            async with asyncio.timeout(5), self._sessions() as session, session.begin():
                await session.connection(
                    execution_options={"isolation_level": "READ COMMITTED"}
                )
                await session.execute(text("SET LOCAL lock_timeout = '2s'"))
                yield session
                if task.cancelling() > baseline:
                    raise asyncio.CancelledError
        except SessionError:
            raise
        except Exception:
            raise SessionError(Status.DEPENDENCY_FAILURE) from None

    async def create(self, scope: Scope) -> str:
        handle = str(uuid4())
        params = _params(scope, handle)
        async with self._transaction() as session:
            await session.execute(
                text("""
                INSERT INTO public.agent_conversations
                    (id, organization, principal, patient, permissions)
                VALUES (:id, :organization, :principal, :patient, CAST(:permissions AS text[]))
            """),
                params,
            )
        return handle

    async def load(self, scope: Scope, handle: str) -> Checkpoint:
        params = _params(scope, handle)
        async with self._transaction() as session:
            row = (await session.execute(text(_READ), params)).one_or_none()
            if row is None:
                raise SessionError(Status.DENIED)
            return Checkpoint(handle, row.completed_generation, tuple(row.history))

    async def clear(self, scope: Scope, handle: str) -> None:
        params = _params(scope, handle)
        async with self._transaction() as session:
            result = await session.execute(
                text(f"""
                UPDATE public.agent_conversations SET active = false,
                    generation = generation + 1, completed_generation = 0,
                    history = '{{}}', {_UNLOCK}
                WHERE {_OWNER} RETURNING id
            """),
                params,
            )
            if result.scalar_one_or_none() is None:
                raise SessionError(Status.DENIED)

    async def claim(self, scope: Scope, handle: str) -> Lease:
        token = uuid4()
        params = _params(scope, handle)
        async with self._transaction() as session:
            # Only a matching active owner can distinguish contention from denial.
            row = (
                await session.execute(text(_READ + " FOR UPDATE"), params)
            ).one_or_none()
            if row is None:
                raise SessionError(Status.DENIED)
            result = await session.execute(
                text(f"""
                UPDATE public.agent_conversations SET
                    generation = generation + 1, lease_token = :token,
                    lease_expires_at = clock_timestamp() + make_interval(secs => :seconds)
                WHERE {_OWNER} AND (lease_token IS NULL OR lease_expires_at <= clock_timestamp())
                RETURNING generation
            """),
                dict(params, token=token, seconds=LEASE_SECONDS),
            )
            generation = result.scalar_one_or_none()
            if generation is None:
                raise SessionError(Status.BUSY)
            checkpoint = Checkpoint(
                handle, row.completed_generation, tuple(row.history)
            )
        return Lease(checkpoint, generation, token)

    async def release(self, scope: Scope, lease: Lease) -> None:
        await self._finish(scope, lease, None)

    async def publish(
        self, scope: Scope, lease: Lease, message: str, answer: str
    ) -> None:
        await self._finish(scope, lease, (message, answer))

    async def _finish(self, scope: Scope, lease: Lease, pair: tuple[str, str] | None):
        params = _params(scope, lease.checkpoint.handle)
        params.update(generation=lease.generation, token=lease.token)
        async with self._transaction(cleanup=pair is None) as session:
            # Check expiry again *after* obtaining the row lock. Derive history
            # from the locked row, never from a caller-provided snapshot.
            row = (
                await session.execute(text(_READ + " FOR UPDATE"), params)
            ).one_or_none()
            if row is None:
                raise SessionError(Status.OWNERSHIP_LOST)
            fields = _UNLOCK
            if pair is not None:
                checkpoint = Checkpoint(
                    lease.checkpoint.handle,
                    row.completed_generation,
                    tuple(row.history),
                )
                params["history"] = list(checkpoint.append(*pair))
                fields += ", history = CAST(:history AS text[]), completed_generation = generation"
            result = await session.execute(
                text(f"""
                UPDATE public.agent_conversations SET {fields}
                WHERE {_FENCE} RETURNING id
            """),
                params,
            )
            if result.scalar_one_or_none() is None:
                raise SessionError(Status.OWNERSHIP_LOST)
