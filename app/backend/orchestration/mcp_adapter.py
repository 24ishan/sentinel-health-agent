"""One authorized synthetic invocation per official SDK stdio session."""

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncContextManager, Callable

from mcp import types
from mcp.client import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from .contracts import Invocation, Scope, Tool
from .graph import MAX_RESULT

_SERVER = Path(__file__).resolve().parents[3] / "tests/fixtures/synthetic_mcp_server.py"
_FIELDS = ("organization", "principal", "patient")
_DEMO = ("demo-org", "demo-nurse", "demo-patient")


class MCPFailure(Exception):
    """No server payload or adapter traceback in the public message."""


def _parameters():
    # SDK 2.4 merges env over six POSIX defaults. Replace every one.
    if sys.platform != "linux" or not os.path.isabs(sys.executable):
        raise MCPFailure("Unsupported synthetic transport")
    return StdioServerParameters(
        command=sys.executable,
        args=["-I", "-B", str(_SERVER)],
        cwd=str(_SERVER.parent),
        env=dict(
            HOME="/nonexistent",
            LOGNAME="demo",
            PATH="/usr/bin:/bin",
            SHELL="/bin/false",
            TERM="dumb",
            USER="demo",
        ),
    )


@asynccontextmanager
async def _stdio():
    with open(os.devnull, "w") as errors:
        async with stdio_client(_parameters(), errlog=errors) as streams:
            async with ClientSession(*streams) as session:
                yield session


def _schema(tool: Tool):
    properties = {field: {"type": "string"} for field in _FIELDS}
    if tool == Tool.ALERTS:
        properties["limit"] = {"type": "integer", "minimum": 1, "maximum": 20}
    return {"type": "object", "properties": properties, "required": list(properties)}


def _validate_listing(page: types.ListToolsResult):
    if (
        not isinstance(page, types.ListToolsResult)
        or page.result_type != "complete"
        or page.next_cursor is not None
        or len(page.tools) != len(Tool)
    ):
        raise MCPFailure
    remaining = set(Tool)
    for item in page.tools:
        tool = Tool(item.name)
        remaining.remove(tool)
        if (
            item.output_schema is not None
            or item.execution is not None
            or json.dumps(item.input_schema, sort_keys=True)
            != json.dumps(_schema(tool), sort_keys=True)
        ):
            raise MCPFailure


def _arguments(call: Invocation, enabled: frozenset[Tool]):
    if type(call) is not Invocation:
        raise MCPFailure("Invocation denied")
    scope = call.scope
    if (
        type(scope) is not Scope
        or type(call.tool) is not Tool
        or call.tool not in enabled
        or call.tool not in scope.permissions
        or (scope.organization, scope.principal, scope.patient) != _DEMO
    ):
        raise MCPFailure("Invocation denied")
    args = {key: getattr(scope, key) for key in _FIELDS}
    if call.tool == Tool.ALERTS:
        if type(call.limit) is not int or not 1 <= call.limit <= 20:
            raise MCPFailure("Invocation denied")
        args["limit"] = call.limit
    elif call.limit is not None:
        raise MCPFailure("Invocation denied")
    return args


def _text(result: types.CallToolResult) -> str:
    if (
        not isinstance(result, types.CallToolResult)
        or result.result_type != "complete"
        or result.is_error is not False
        or result.structured_content is not None
        or len(result.content) != 1
    ):
        raise MCPFailure
    block = result.content[0]
    if (
        not isinstance(block, types.TextContent)
        or block.type != "text"
        or type(block.text) is not str
        or len(block.text) > MAX_RESULT
        or not block.text.strip()
    ):
        raise MCPFailure
    return block.text


def _check_cancelled():
    if asyncio.current_task().cancelling():
        raise asyncio.CancelledError


class MCPExecutor:
    def __init__(
        self,
        *,
        enabled: frozenset[Tool],
        connect: Callable[[], AsyncContextManager[ClientSession]] = _stdio,
    ):
        self._enabled = frozenset(Tool(t) for t in enabled)
        self._connect = connect

    async def __call__(self, call: Invocation) -> str:
        args = _arguments(call, self._enabled)
        _check_cancelled()
        try:
            async with asyncio.timeout(10), self._connect() as session:
                _check_cancelled()
                hello = await session.initialize()
                if (
                    hello.protocol_version != "2025-11-25"
                    or hello.capabilities.tools is None
                ):
                    raise MCPFailure
                _check_cancelled()
                _validate_listing(await session.list_tools())
                _check_cancelled()
                answer = _text(await session.call_tool(call.tool.value, args))
            _check_cancelled()
            return answer
        except Exception:
            _check_cancelled()
        raise MCPFailure("MCP invocation failed")
