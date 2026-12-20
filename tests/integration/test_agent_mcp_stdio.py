"""Separately authorized real stdio only. No application services."""

import asyncio
import os
from unittest.mock import patch

import pytest
from agent_stdio_support import track_children as track_children
from mcp.client import ClientSession

with patch("dotenv.load_dotenv"):
    from app.backend.orchestration.contracts import Invocation, Scope, Tool
    from app.backend.orchestration.mcp_adapter import MCPExecutor


@pytest.mark.skipif(
    os.getenv("SENTINEL_TEST_MCP_STDIO") != "1",
    reason="Requires controlled stdio authorization",
)
def test_real_synthetic_stdio(children):
    async def scenario():
        scope = Scope(
            organization="demo-org",
            principal="demo-nurse",
            patient="demo-patient",
            permissions=frozenset(Tool),
        )
        execute = MCPExecutor(enabled=scope.permissions)
        assert (
            await execute(Invocation(Tool.PROFILE, scope))
            == "Fictional profile: River Example"
        )
        assert (
            await execute(Invocation(Tool.HISTORY, scope))
            == "Fictional history: seasonal allergies"
        )
        assert (
            await execute(Invocation(Tool.ALERTS, scope, 1))
            == "Fictional alerts: sample A"
        )

    asyncio.run(scenario())
    assert len(children) == 3


@pytest.mark.skipif(
    os.getenv("SENTINEL_TEST_MCP_STDIO") != "1",
    reason="Requires controlled stdio authorization",
)
def test_cancel_live_transport(children, monkeypatch):
    async def scenario():
        discovered = asyncio.Event()
        original = ClientSession.list_tools

        async def pause_after_listing(session):
            await original(session)
            discovered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(ClientSession, "list_tools", pause_after_listing)
        scope = Scope(
            organization="demo-org",
            principal="demo-nurse",
            patient="demo-patient",
            permissions=frozenset(Tool),
        )
        execute = MCPExecutor(enabled=scope.permissions)
        task = asyncio.create_task(execute(Invocation(Tool.PROFILE, scope)))
        try:
            await asyncio.wait_for(discovered.wait(), 8)
            assert len(children) == 1 and children[0].returncode is None
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())
