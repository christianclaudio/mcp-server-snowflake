"""governance_use_connection tells clients when the tool list changed.

A read-only profile hides the mutating tools from ``tools/list``, so a client that listed
tools before a switch holds a stale list afterwards. Two paths, one per protocol era
(https://modelcontextprotocol.io/specification/2026-07-28/server/tools#list-changed-notification):

* 2026-07-28 has no standing channel to the client. ``FastMCP.notify_tools_changed`` reaches the
  clients that opened a ``subscriptions/listen`` stream with ``toolsListChanged``.
* A handshake-era session gets ``notifications/tools/list_changed`` from the switching request.

Offline only: ``SnowflakeClient.get_connection`` is patched out.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.messages import MessageHandler
from mcp.types import ToolListChangedNotification

from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import SnowflakeClient
from snowflake_mcp.server import create_server

PROFILES = (
    '[writable]\naccount = "acc"\nuser = "usr"\n\n'
    '[other]\naccount = "acc"\nuser = "usr"\n\n'
    '[locked]\naccount = "acc"\nuser = "usr"\nread_only = true\n'
)
MUTATING = "queries_execute_dml"
TIMEOUT = 5


class Recorder(MessageHandler):
    """Count the ``notifications/tools/list_changed`` a client receives."""

    def __init__(self) -> None:
        super().__init__()
        self.changed = 0
        self.arrived = asyncio.Event()

    async def on_tool_list_changed(self, message: ToolListChangedNotification) -> None:
        self.changed += 1
        self.arrived.set()


@pytest.fixture(autouse=True)
def _profiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SNOWFLAKE_MCP_READONLY", "SNOWFLAKE_USER", "SNOWFLAKE_ACCOUNT"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "connections.toml"
    path.write_text(PROFILES, encoding="utf-8")
    monkeypatch.setenv("SNOWFLAKE_CONNECTIONS_FILE", str(path))
    monkeypatch.setattr(SnowflakeClient, "get_connection", lambda self: None)


@pytest.fixture
def server() -> FastMCP:
    client = SnowflakeClient(config=SnowflakeConfig.from_env_or_config(connection_name="writable"))
    client.execute_query = MagicMock(return_value={"data": [], "columns": []})  # type: ignore[method-assign]
    return create_server(client=client)


async def _names(client: Client[Any]) -> set[str]:
    return {tool.name for tool in await client.list_tools()}


async def _switch(client: Client[Any], name: str) -> Any:
    return await client.call_tool("governance_use_connection", {"connection_name": name}, raise_on_error=False)


async def test_handshake_era_session_is_notified_and_relists(server: FastMCP) -> None:
    recorder = Recorder()
    async with Client(server, mode="legacy", message_handler=recorder) as client:
        assert client.protocol_version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        capabilities = client.server_capabilities
        assert capabilities is not None
        assert capabilities.tools is not None
        assert capabilities.tools.list_changed is True
        before = await _names(client)
        assert MUTATING in before

        result = await _switch(client, "locked")
        assert not result.is_error
        await asyncio.wait_for(recorder.arrived.wait(), TIMEOUT)

        after = await _names(client)
    assert recorder.changed == 1
    assert MUTATING not in after
    assert after < before
    assert "governance_get_current_context" in after


async def test_listening_client_is_notified_and_its_cache_is_cleared(server: FastMCP) -> None:
    recorder = Recorder()
    async with Client(server, mode="auto", cache=True, message_handler=recorder) as client:
        assert client.protocol_version == "2026-07-28"
        capabilities = client.server_capabilities
        assert capabilities is not None
        assert capabilities.tools is not None
        assert capabilities.tools.list_changed is True
        before = await _names(client)
        assert MUTATING in before
        assert await _names(client) == before  # served from the client cache until it is evicted

        async with client.listen(tools_list_changed=True) as subscription:
            assert subscription.honored.tools_list_changed is True
            result = await _switch(client, "locked")
            assert not result.is_error
            event = await asyncio.wait_for(subscription.__anext__(), TIMEOUT)
            assert type(event).__name__ == "ToolsListChanged"
            after = await _names(client)
    assert MUTATING not in after
    assert after < before
    assert recorder.changed == 1  # delivered once, over the stream; the request itself carries none


async def test_other_profile_with_the_same_tools_is_still_announced(server: FastMCP) -> None:
    recorder = Recorder()
    async with Client(server, mode="legacy", message_handler=recorder) as client:
        before = await _names(client)
        result = await _switch(client, "other")
        assert not result.is_error
        await asyncio.wait_for(recorder.arrived.wait(), TIMEOUT)
        assert await _names(client) == before
    assert recorder.changed == 1


async def test_switch_to_the_same_profile_sends_nothing(server: FastMCP) -> None:
    recorder = Recorder()
    async with Client(server, mode="legacy", message_handler=recorder) as client:
        result = await _switch(client, "writable")
        assert not result.is_error
        await client.list_tools()
    assert recorder.changed == 0


async def test_unknown_profile_sends_nothing(server: FastMCP) -> None:
    recorder = Recorder()
    async with Client(server, mode="legacy", message_handler=recorder) as client:
        result = await _switch(client, "no_such_profile")
        assert result.is_error
        assert MUTATING in await _names(client)
    assert recorder.changed == 0


async def test_switch_that_fails_after_changing_the_profile_still_notifies(
    monkeypatch: pytest.MonkeyPatch, server: FastMCP
) -> None:
    """``switch_connection`` swaps the config before its last connect, so the state can move on an error."""
    calls: list[str] = []

    def connect(self: SnowflakeClient) -> None:
        calls.append(self.config.connection_name or "")
        if len(calls) == 2:
            raise RuntimeError("second connect fails")

    monkeypatch.setattr(SnowflakeClient, "get_connection", connect)
    recorder = Recorder()
    async with Client(server, mode="legacy", message_handler=recorder) as client:
        result = await _switch(client, "locked")
        assert result.is_error
        await asyncio.wait_for(recorder.arrived.wait(), TIMEOUT)
        assert MUTATING not in await _names(client)
    assert calls == ["locked", "locked"]
    assert recorder.changed == 1


async def test_a_failed_notification_does_not_fail_the_switch(
    monkeypatch: pytest.MonkeyPatch, server: FastMCP, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(self: FastMCP) -> None:
        raise RuntimeError("bus down")

    monkeypatch.setattr(FastMCP, "notify_tools_changed", broken)
    caplog.set_level(logging.WARNING, logger="snowflake_mcp")
    async with Client(server, mode="legacy") as client:
        result = await _switch(client, "locked")
        assert not result.is_error
        assert MUTATING not in await _names(client)
    assert "Could not send the tools list_changed notification." in caplog.text
    assert "bus down" not in caplog.text


async def test_in_process_call_without_a_session_still_switches(server: FastMCP) -> None:
    result = await server.call_tool("governance_use_connection", {"connection_name": "locked"})
    assert result.structured_content is not None
    assert result.structured_content["status"] == "success"
