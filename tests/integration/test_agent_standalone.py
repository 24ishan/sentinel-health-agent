"""Explicitly gated, owned PG17 database and real synthetic MCP transport."""

import asyncio
import os
from unittest.mock import patch

import pytest

import test_agent_conversations_postgres as pg
from agent_stdio_support import track_children as track_children

with patch("dotenv.load_dotenv"):
    from app.backend.orchestration.contracts import Scope, Status, Tool, Turn
    from app.backend.orchestration.graph import Orchestrator
    from app.backend.orchestration.mcp_adapter import MCPExecutor
    from app.backend.orchestration.sessions import Conversations

server = pg.server
database = pg.database
pytestmark = [
    pg.pytestmark,
    pytest.mark.skipif(
        os.getenv("SENTINEL_TEST_MCP_STDIO") != "1",
        reason="Requires controlled stdio authorization",
    ),
]


def test_standalone(server, database, children):
    async def scenario():
        scope = Scope(
            organization="demo-org",
            principal="demo-nurse",
            patient="demo-patient",
            permissions=frozenset({Tool.PROFILE}),
        )
        prompts = []
        invocations = []
        evidence = "Fictional profile: River Example"

        async def model(prompt):
            prompts.append(prompt)
            if prompt.observations:
                return {"text": prompt.observations[0].result, "calls": []}
            tool = Tool.HISTORY if prompt.history else Tool.PROFILE
            return {
                "text": "",
                "calls": [{"name": tool.value, "id": "one", "args": {}}],
            }

        def coordinator(store):
            executor = MCPExecutor(enabled=frozenset(Tool))

            async def execute(invocation):
                invocations.append(invocation)
                return await executor(invocation)

            return Conversations(
                Orchestrator(model, execute, enabled=frozenset(Tool)), store
            )

        async with pg.store_for(server, database) as store:
            first = coordinator(store)
            handle = await first.create(scope)
            turn = Turn("summary", handle)
            result = await first.run(turn, scope)
            assert result.status == Status.SUCCESS and result.text == evidence
            assert result.tools_used == (Tool.PROFILE,) and result.attempts == 1
            assert len(children) == 1 and children[0].returncode is not None
            assert prompts[1].observations[0].result == evidence

        async with pg.store_for(server, database) as fresh:
            second = coordinator(fresh)
            saved = await second.load(scope, handle)
            assert saved.completed_generation == 1 and saved.history == (
                "summary",
                evidence,
            )
            denied = await second.run(turn, scope)
            assert prompts[2].history == saved.history and not prompts[2].observations
            assert denied.status == Status.DENIED and denied.rejected == 1
            assert denied.attempts == 0 and not denied.tools_used
            assert len(invocations) == len(children) == 1
            assert await second.load(scope, handle) == saved

    asyncio.run(scenario())
