"""Observe real SDK 2.4.0 process handles without replacing the transport."""

from pathlib import Path

import pytest
from mcp.client import stdio


@pytest.fixture(name="children")
def track_children(monkeypatch, request):
    spawn = stdio._create_platform_compatible_process
    owned = []

    async def observe(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        owned.append(process)
        return process

    monkeypatch.setattr(stdio, "_create_platform_compatible_process", observe)
    yield owned
    reporter = request.config.pluginmanager.get_plugin("terminalreporter")
    for process in owned:
        assert process.returncode is not None, f"Child {process.pid} still running"
        assert not Path(f"/proc/{process.pid}").exists()
        if reporter:
            reporter.write_line(
                f"Reaped MCP child {process.pid} (exit {process.returncode})"
            )
