"""PostgreSQL SQL compilation and real SQLAlchemy result handling, no engine."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, patch

import pytest
from sqlalchemy.dialects.postgresql import asyncpg
from sqlalchemy.engine.result import IteratorResult, SimpleResultMetaData
from sqlalchemy.exc import SQLAlchemyError

with patch("dotenv.load_dotenv"):
    from app.backend.authorization.contracts import (
        AuthorizationSnapshot,
        EstablishedIdentity,
        Failure,
        IdentityFact,
        Membership,
        PatientGrant,
        Selection,
    )
    from app.backend.authorization.postgres import PostgresSnapshotReader
    from app.backend.authorization.service import AuthorizationService
    from app.backend.orchestration.contracts import Scope, Tool


SUBJECT = EstablishedIdentity(principal="Nurse'A")
TARGET = Selection(organization="Org:B", patient="Case-007")
KEY = dict(principal=SUBJECT.principal, **TARGET.model_dump())
ROW = dict(
    **KEY,
    role_name="reader",
    identity_active=True,
    organization_active=True,
    membership_active=True,
    owner_active=True,
    grant_active=True,
)
POLICY = {"reader": frozenset({Tool.PROFILE})}


def rows(*records):
    columns = list(records[0] if records else ROW)
    return IteratorResult(
        SimpleResultMetaData(columns),
        iter(tuple(record[col] for col in columns) for record in records),
    )


class Sessions:
    """Observe the factory, transaction and session boundaries around fake I/O."""

    def __init__(self, *results):
        self.execute = AsyncMock(side_effect=results)
        self.connection = AsyncMock()
        self.events = []

    @asynccontextmanager
    async def __call__(self):
        self.events.append("open")
        try:
            yield self
        finally:
            self.events.append("close")

    @asynccontextmanager
    async def begin(self):
        self.events.append("begin")
        try:
            yield
        except BaseException:
            self.events.append("rollback")
            raise
        else:
            self.events.append("commit")


def read(sessions):
    return asyncio.run(PostgresSnapshotReader(sessions)(SUBJECT, TARGET))


def test_single_bound_read_and_exact_snapshot():
    sessions = Sessions(rows(ROW))
    assert read(sessions) == AuthorizationSnapshot(
        identity=IdentityFact(principal=SUBJECT.principal, active=True),
        membership=Membership(
            principal=SUBJECT.principal,
            organization=TARGET.organization,
            role="reader",
            active=True,
        ),
        grant=PatientGrant(**KEY, active=True),
    )
    assert sessions.events == ["open", "begin", "commit", "close"]
    sessions.connection.assert_awaited_once_with(
        execution_options={"isolation_level": "READ COMMITTED"}
    )
    sessions.execute.assert_awaited_once()
    statement, parameters = sessions.execute.await_args.args
    compiled = statement.compile(dialect=asyncpg.dialect())
    sql = " ".join(str(compiled).split())
    assert parameters == KEY and compiled.params.keys() == KEY.keys()
    for name, value in KEY.items():
        assert value not in sql
        assert f"g.{name} = ${compiled.positiontup.index(name) + 1}" in sql
    assert sql.count("SELECT") == 1 and "LIMIT" not in sql
    assert "m.organization = g.organization AND m.principal = g.principal" in sql
    assert "p.organization = g.organization AND p.patient = g.patient" in sql
    assert (
        "i.principal = m.principal" in sql and "o.organization = m.organization" in sql
    )
    assert "AND i.active AND o.active AND m.active AND p.active AND g.active" in sql


@pytest.mark.parametrize("flag", [key for key in ROW if key.endswith("_active")])
@pytest.mark.parametrize("state", [False, 1, None, "true"])
def test_any_inactive_or_invalid_state_denies(flag, state):
    assert read(Sessions(rows({**ROW, flag: state}))) is None


@pytest.mark.parametrize(
    "change",
    [
        {"principal": "nurse'A"},
        {"organization": "org:B"},
        {"patient": "case-007"},
        {"principal": "other"},
        {"organization": "other"},
        {"patient": "other"},
        {"role_name": None},
        {"role_name": "two roles"},
        {"role_name": "bad\u200b"},
        {"role_name": 123},
        {"permissions": ["extra"]},
    ],
)
def test_wrong_tuple_or_malformed_row_denied(change):
    assert read(Sessions(rows({**ROW, **change}))) is None


def test_missing_column_and_ambiguous_results():
    partial = ROW.copy()
    del partial["role_name"]
    for result in (
        rows(),
        rows(partial),
        rows(ROW, ROW),
        rows(ROW, dict(ROW, role_name="other")),
    ):
        assert read(Sessions(result)) is None


def test_service_rechecks_access_and_controls_role_policy():
    async def scenario():
        sessions = Sessions(
            rows(ROW), rows(), rows(dict(ROW, role_name="admin")), rows(ROW, ROW)
        )
        service = AuthorizationService(PostgresSnapshotReader(sessions), POLICY)
        assert await service.authorize(SUBJECT, selectors=TARGET.model_dump()) == Scope(
            **KEY, permissions=POLICY["reader"]
        )
        for _ in range(3):
            assert (
                await service.authorize(SUBJECT, selectors=TARGET.model_dump())
                is Failure.DENIED
            )
        assert sessions.events == ["open", "begin", "commit", "close"] * 4
        assert sessions.execute.await_count == 4

    asyncio.run(scenario())


@pytest.mark.parametrize("error", [SQLAlchemyError, TimeoutError, ConnectionError])
def test_operation_failure_propagates_once_and_service_sanitizes(error, caplog):
    sessions = Sessions(error("private"))
    with pytest.raises(error):
        read(sessions)
    assert sessions.events == ["open", "begin", "rollback", "close"]
    sessions.execute.assert_awaited_once()
    service = AuthorizationService(
        PostgresSnapshotReader(Sessions(error("private"))), POLICY
    )
    decision = asyncio.run(service.authorize(SUBJECT, selectors=TARGET.model_dump()))
    assert decision is Failure.DEPENDENCY_FAILURE
    assert "private" not in caplog.text + repr(decision)


def test_cancellation_rolls_back_and_closes():
    async def scenario():
        entered = asyncio.Event()

        async def block(*args):
            entered.set()
            await asyncio.Event().wait()

        sessions = Sessions()
        sessions.execute.side_effect = block
        service = AuthorizationService(PostgresSnapshotReader(sessions), POLICY)
        task = asyncio.create_task(
            service.authorize(SUBJECT, selectors=TARGET.model_dump())
        )
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        sessions.execute.assert_awaited_once()
        assert sessions.events == ["open", "begin", "rollback", "close"]

    asyncio.run(scenario())


def test_deny_non_mapping_even_if_convertible_to_dict():
    result = Mock()
    result.mappings.return_value.one_or_none.return_value = list(ROW.items())
    assert read(Sessions(result)) is None


def test_failure_on_transaction_exit_never_issues_scope():
    class FailedCommit(Sessions):
        @asynccontextmanager
        async def begin(self):
            yield
            raise SQLAlchemyError("sensitive")

    sessions = FailedCommit(rows(ROW))
    service = AuthorizationService(PostgresSnapshotReader(sessions), POLICY)
    decision = asyncio.run(service.authorize(SUBJECT, selectors=TARGET.model_dump()))
    assert decision is Failure.DEPENDENCY_FAILURE
    assert sessions.events == ["open", "close"]
    sessions.execute.assert_awaited_once()
