"""Opt-in combined security scenario. Only the disposable 005 and 006 fixture."""

import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker

import test_identity_bindings_postgres as pg
from tests.security_scenario import exercise
from tests.unit import test_authentication as tokens

key = tokens.key
claims = tokens.claims

server = pg.server
database = pg.database
bindings = pg.bindings
pytestmark = pg.pytestmark


def test_combined_security(server, bindings, key, claims):
    with server.connect(bindings) as writer:
        # Existing 005 seed grants Demo only East/Alpha. Add an ungranted
        # same-tenant target and another principal's valid West/Beta grant.
        assert writer.autocommit
        writer.execute("INSERT INTO auth_patient_owners VALUES ('Gamma','East',true)")
        writer.execute(
            "INSERT INTO auth_patient_grants VALUES ('West','Other','Beta',true)"
        )

        def set_binding(active):
            result = writer.execute(
                """UPDATE auth_identity_bindings SET active=%s
                   WHERE issuer=%s AND subject=%s AND principal='Demo' AND active<>%s""",
                (active, *pg.PAIR, active),
            )
            assert result.rowcount == 1

        def revoke_grant():
            result = writer.execute(
                """UPDATE auth_patient_grants SET active=false
                   WHERE organization='East' AND principal='Demo' AND patient='Alpha' AND active"""
            )
            assert result.rowcount == 1

        async def scenario():
            engine = server.engine(bindings)
            try:
                await exercise(
                    key,
                    claims,
                    pg.PAIR,
                    async_sessionmaker(engine),
                    set_binding,
                    revoke_grant,
                )
            finally:
                await engine.dispose()

        asyncio.run(scenario())
