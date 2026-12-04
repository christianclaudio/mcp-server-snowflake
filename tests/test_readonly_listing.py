"""Startup read-only lists only read-only tools; a later connection switch keeps the list and refuses writes."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import NotFoundError, ToolError
from fastmcp.server.middleware import MiddlewareContext
from scripts import check_tool_contract

from snowflake_mcp.cli import main
from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import SnowflakeClient
from snowflake_mcp.errors import SafetyViolationError
from snowflake_mcp.middleware import ReadOnlyGateMiddleware
from snowflake_mcp.server import create_server


@pytest.fixture(autouse=True)
def _no_ambient_snowflake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear every SNOWFLAKE_* variable and point both config homes at empty directories."""
    for name in [key for key in os.environ if key.startswith("SNOWFLAKE_")]:
        monkeypatch.delenv(name)
    empty = tmp_path / "empty_home"
    empty.mkdir()
    monkeypatch.setenv("SNOWFLAKE_HOME", str(empty))
    monkeypatch.setenv("HOME", str(empty))


def _client(*, read_only: bool = False) -> SnowflakeClient:
    cfg = SnowflakeConfig(account="test_acc", user="test_user", read_only=read_only)
    client = SnowflakeClient(config=cfg)
    client.execute_query = MagicMock(return_value={"data": [], "columns": []})  # type: ignore[method-assign]
    return client


def _registered(srv: FastMCP) -> dict[str, object]:
    return dict(srv._tool_manager._tools)  # type: ignore[attr-defined]


def _annotated_read_only(srv: FastMCP) -> set[str]:
    return {
        name
        for name, tool in _registered(srv).items()
        if getattr(tool, "annotations", None) and tool.annotations.read_only_hint  # type: ignore[attr-defined]
    }


async def _listed(srv: FastMCP) -> set[str]:
    return {tool.name for tool in await srv.list_tools()}


async def _assert_read_only_catalog(srv: FastMCP, client: SnowflakeClient) -> None:
    names = await _listed(srv)
    expected = _annotated_read_only(srv)
    assert expected
    assert expected < set(_registered(srv))
    assert names == expected
    assert "queries_execute_dml" not in names
    with pytest.raises(ToolError, match="read-only"):
        await srv.call_tool("queries_execute_dml", {"statement": "DELETE FROM t", "confirm": True})
    client.execute_query.assert_not_called()  # type: ignore[attr-defined]


def _connections_file(tmp_path: Path, body: str) -> Path:
    toml_file = tmp_path / "connections.toml"
    toml_file.write_text(body, encoding="utf-8")
    return toml_file


async def test_env_flag_lists_only_read_only_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """SNOWFLAKE_MCP_READONLY=1 hides mutating tools even on a config built without it."""
    monkeypatch.setenv("SNOWFLAKE_MCP_READONLY", "1")
    client = _client()
    assert client.config.read_only is False
    await _assert_read_only_catalog(create_server(client=client), client)


async def test_env_flag_through_config_lists_only_read_only_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The env flag read into SnowflakeConfig hides mutating tools."""
    toml_file = _connections_file(tmp_path, '[writable]\naccount = "acc"\nuser = "usr"\n')
    monkeypatch.setenv("SNOWFLAKE_MCP_READONLY", "1")
    cfg = SnowflakeConfig.from_env_or_config(connection_name="writable", config_path=str(toml_file))
    assert cfg.connection_name == "writable"
    assert cfg.read_only is True
    monkeypatch.delenv("SNOWFLAKE_MCP_READONLY")
    client = SnowflakeClient(config=cfg)
    client.execute_query = MagicMock(return_value={"data": [], "columns": []})  # type: ignore[method-assign]
    await _assert_read_only_catalog(create_server(client=client), client)


async def test_config_read_only_lists_only_read_only_tools() -> None:
    """read_only=True on the config hides mutating tools."""
    client = _client(read_only=True)
    await _assert_read_only_catalog(create_server(client=client), client)


async def test_connections_toml_read_only_lists_only_read_only_tools(tmp_path: Path) -> None:
    """read_only = true in connections.toml hides mutating tools."""
    toml_file = _connections_file(tmp_path, '[default]\naccount = "acc"\nuser = "usr"\nread_only = true\n')
    cfg = SnowflakeConfig.from_env_or_config(connection_name="default", config_path=str(toml_file))
    assert cfg.connection_name == "default"
    assert cfg.read_only is True
    client = SnowflakeClient(config=cfg)
    client.execute_query = MagicMock(return_value={"data": [], "columns": []})  # type: ignore[method-assign]
    await _assert_read_only_catalog(create_server(client=client), client)


async def test_cli_readonly_flag_lists_only_read_only_tools() -> None:
    """--readonly sets the config flag before the server is built."""
    built: list[FastMCP] = []

    def _capture(**kwargs: object) -> FastMCP:
        srv = create_server(**kwargs)  # type: ignore[arg-type]
        built.append(srv)
        return srv

    cfg = SnowflakeConfig(account="acc", user="usr")
    with patch("sys.argv", ["snowflake-mcp", "--readonly", "--transport", "stdio"]):
        with patch("snowflake_mcp.cli.SnowflakeConfig.from_env_or_config", return_value=cfg):
            with patch("snowflake_mcp.cli.create_server", side_effect=_capture):
                with patch("snowflake_mcp.cli.signal.signal") as install_handler:
                    with patch("fastmcp.FastMCP.run"):
                        main()
    assert install_handler.called
    assert cfg.read_only is True
    assert await _listed(built[0]) == _annotated_read_only(built[0])


_SWITCH_TOML = (
    '[writable]\naccount = "acc"\nuser = "usr"\n\n'
    '[zz_conn_ro]\naccount = "acct_zz_locked"\nuser = "user_zz_locked"\nrole = "ROLE_ZZ_LOCKED"\n'
    'warehouse = "WH_ZZ_LOCKED"\nread_only = true\n'
)
_LOCKED_VALUES = ("zz_conn_ro", "acct_zz_locked", "user_zz_locked", "ROLE_ZZ_LOCKED", "WH_ZZ_LOCKED")
_DML = {"statement": "DELETE FROM t", "confirm": True}


def _switchable_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SnowflakeClient:
    """A writable client whose connections.toml also holds a read_only ``zz_conn_ro`` profile."""
    monkeypatch.setenv("SNOWFLAKE_CONNECTIONS_FILE", str(_connections_file(tmp_path, _SWITCH_TOML)))
    monkeypatch.setattr(SnowflakeClient, "get_connection", lambda self: None)
    client = SnowflakeClient(config=SnowflakeConfig.from_env_or_config(connection_name="writable"))
    client.execute_query = MagicMock(return_value={"data": [], "columns": []})  # type: ignore[method-assign]
    assert client.config.read_only is False
    return client


async def _ordered(srv: FastMCP) -> list[str]:
    return [tool.name for tool in await srv.list_tools()]


async def test_switch_to_read_only_connection_keeps_catalog_and_refuses_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tools/list stays the same after a switch to a read_only profile; the gate refuses writes at call time."""
    client = _switchable_client(tmp_path, monkeypatch)
    srv = create_server(client=client)
    before = await _ordered(srv)
    assert set(before) == set(_registered(srv))

    await srv.call_tool("governance_use_connection", {"connection_name": "zz_conn_ro"})
    assert client.config.connection_name == "zz_conn_ro"
    assert client.config.read_only is True

    assert await _ordered(srv) == before
    client.execute_query.reset_mock()  # type: ignore[attr-defined]
    with pytest.raises(ToolError, match="tool 'queries_execute_dml' blocked"):
        await srv.call_tool("queries_execute_dml", _DML)
    client.execute_query.assert_not_called()  # type: ignore[attr-defined]
    with pytest.raises(ToolError, match="tool 'governance_use_connection' blocked"):
        await srv.call_tool("governance_use_connection", {"connection_name": "writable"})
    assert client.config.connection_name == "zz_conn_ro"

    allowed = await srv.call_tool("queries_query", {"query": "SELECT 1"})
    assert allowed.is_error is False
    client.execute_query.assert_called()  # type: ignore[attr-defined]


async def test_switched_denial_names_only_cause_and_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The refusal after a switch carries the cause and tool name, never the connection's identity."""
    client = _switchable_client(tmp_path, monkeypatch)
    srv = create_server(client=client)
    await srv.call_tool("governance_use_connection", {"connection_name": "zz_conn_ro"})

    with pytest.raises(ToolError) as refused:
        await srv.call_tool("queries_execute_dml", _DML)
    text = str(refused.value)
    assert "Denied in read-only mode" in text
    assert "the active connection's profile is read_only" in text
    assert "startup read-only" not in text
    assert "restart" not in text
    assert "tool 'queries_execute_dml' blocked" in text
    for value in _LOCKED_VALUES:
        assert value not in text

    with pytest.raises(ToolError) as switch:
        await srv.call_tool("governance_use_connection", {"connection_name": "writable"})
    switch_text = str(switch.value)
    assert "the active connection's profile is read_only" in switch_text
    assert "tool 'governance_use_connection' blocked" in switch_text
    assert "Switching is blocked while a read-only connection is active" in switch_text
    assert "restart" in switch_text
    for value in _LOCKED_VALUES:
        assert value not in switch_text


async def test_startup_read_only_wins_over_active_read_only() -> None:
    """The startup cause is named even when the active connection is also read_only."""
    client = _client(read_only=True)
    srv = create_server(client=client)
    before = await _ordered(srv)
    client.config = SnowflakeConfig(
        account="acct_zz_locked", user="user_zz_locked", connection_name="zz_conn_ro", read_only=True
    )
    with pytest.raises(ToolError) as refused:
        await srv.call_tool("queries_execute_dml", _DML)
    text = str(refused.value)
    assert "startup read-only" in text
    assert "SNOWFLAKE_MCP_READONLY=1" in text
    assert "active connection" not in text
    assert "tool 'queries_execute_dml' blocked" in text
    for value in _LOCKED_VALUES:
        assert value not in text
    assert await _ordered(srv) == before
    client.execute_query.assert_not_called()  # type: ignore[attr-defined]


async def test_startup_read_only_stays_sticky_after_a_writable_config_swap() -> None:
    """A writable config swapped in later does not lift startup read-only: list filtered, writes refused."""
    client = _client(read_only=True)
    srv = create_server(client=client)
    before = await _ordered(srv)
    assert set(before) == _annotated_read_only(srv)
    client.config = SnowflakeConfig(account="acc", user="usr", connection_name="writable")
    assert client.config.read_only is False

    assert await _ordered(srv) == before
    with pytest.raises(ToolError, match="startup read-only"):
        await srv.call_tool("queries_execute_dml", _DML)
    client.execute_query.assert_not_called()  # type: ignore[attr-defined]


async def test_gate_message_per_cause_and_both() -> None:
    """The gate names the startup cause, the active-connection cause, or the startup cause when both apply."""
    create_server(client=_client())
    startup = SnowflakeConfig(account="acc", user="usr", read_only=True)
    writable = SnowflakeConfig(account="acc", user="usr")
    context = MiddlewareContext(message=SimpleNamespace(name="queries_execute_dml"), method="tools/call")
    call_next = AsyncMock(return_value="ok")

    for config, active, cause in (
        (startup, writable, "startup read-only"),
        (writable, startup, "the active connection's profile is read_only"),
        (startup, startup, "startup read-only"),
    ):
        gate = ReadOnlyGateMiddleware(config, lambda active=active: active)
        with pytest.raises(SafetyViolationError) as refused:
            await gate.on_message(context, call_next)
        text = str(refused.value)
        assert "Denied in read-only mode (" in text
        assert cause in text
        assert "tool 'queries_execute_dml' blocked." in text
    call_next.assert_not_called()

    open_gate = ReadOnlyGateMiddleware(writable, lambda: writable)
    assert await open_gate.on_message(context, call_next) == "ok"


async def test_switch_to_read_only_with_tool_search_refuses_proxied_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The call_tool proxy of tool search runs middleware, so a switched read_only profile refuses its writes."""
    client = _switchable_client(tmp_path, monkeypatch)
    srv = create_server(client=client, enable_tool_search=True)
    before = await _ordered(srv)
    assert set(before) == {"search_tools", "call_tool"}

    switch = {"name": "governance_use_connection", "arguments": {"connection_name": "zz_conn_ro"}}
    await srv.call_tool("call_tool", switch)
    assert client.config.read_only is True
    assert await _ordered(srv) == before

    with pytest.raises(ToolError, match="tool 'queries_execute_dml' blocked"):
        await srv.call_tool("call_tool", {"name": "queries_execute_dml", "arguments": _DML})
    client.execute_query.assert_not_called()  # type: ignore[attr-defined]

    allowed = await srv.call_tool("call_tool", {"name": "queries_query", "arguments": {"query": "SELECT 1"}})
    assert allowed.is_error is False
    client.execute_query.assert_called()  # type: ignore[attr-defined]


async def test_concealed_name_stays_unknown_after_a_read_only_switch() -> None:
    """Under profile=readonly a concealed tool is unknown, not a read-only denial, whatever config is active."""
    client = _client()
    srv = create_server(client=client, profile="readonly")
    client.config = SnowflakeConfig(account="acc", user="usr", connection_name="zz_conn_ro", read_only=True)
    with pytest.raises(NotFoundError, match="Unknown tool"):
        await srv.call_tool("queries_execute_dml", _DML)
    client.execute_query.assert_not_called()  # type: ignore[attr-defined]


async def test_flag_off_lists_every_tool() -> None:
    """With every read-only path off, tools/list carries every registered tool."""
    srv = create_server(client=_client())
    names = await _listed(srv)
    assert names == set(_registered(srv))
    assert "queries_execute_dml" in names


async def test_invoke_function_is_hidden_in_read_only_and_presigned_url_stays() -> None:
    """A function call is not read-only. A presigned URL stays listed and is open-world."""
    writable = _client()
    full = create_server(client=writable)
    tools = {tool.name: tool for tool in await full.list_tools()}
    invoke = tools["programmability_invoke_function"]
    presigned = tools["stages_get_presigned_url"]
    assert invoke.annotations is not None
    assert invoke.annotations.read_only_hint is False
    assert invoke.annotations.idempotent_hint is False
    assert invoke.annotations.destructive_hint is True
    assert invoke.annotations.open_world_hint is True
    assert presigned.annotations is not None
    assert presigned.annotations.read_only_hint is True
    assert presigned.annotations.idempotent_hint is True
    assert presigned.annotations.open_world_hint is True
    assert presigned.description is not None
    assert presigned.description.lower().count("until it expires") == 1
    writable.execute_query.reset_mock()  # type: ignore[attr-defined]
    with pytest.raises(ToolError, match="confirm=True"):
        await full.call_tool(
            "programmability_invoke_function",
            {"function_signature": "F()", "database": "DB", "schema_name": "SCH"},
        )
    writable.execute_query.assert_not_called()  # type: ignore[attr-defined]
    called = await full.call_tool(
        "programmability_invoke_function",
        {"function_signature": "F()", "database": "DB", "schema_name": "SCH", "confirm": True},
    )
    assert called.is_error is False
    writable.execute_query.assert_called()  # type: ignore[attr-defined]

    locked_client = _client(read_only=True)
    locked = create_server(client=locked_client)
    locked_names = await _listed(locked)
    assert "programmability_invoke_function" not in locked_names
    assert "stages_get_presigned_url" in locked_names
    with pytest.raises(ToolError, match="read-only"):
        await locked.call_tool(
            "programmability_invoke_function",
            {"function_signature": "F()", "confirm": True},
        )
    with pytest.raises(ToolError, match="read-only"):
        await _registered(locked)["programmability_invoke_function"].fn("F()", confirm=True)  # type: ignore[attr-defined]
    locked_client.execute_query.assert_not_called()  # type: ignore[attr-defined]

    readonly = create_server(client=_client(), profile="readonly")
    readonly_names = await _listed(readonly)
    assert "programmability_invoke_function" not in readonly_names
    assert "stages_get_presigned_url" in readonly_names
    with pytest.raises(NotFoundError, match="Unknown tool"):
        await readonly.call_tool("programmability_invoke_function", {"function_signature": "F()"})


def test_tool_contract_ignores_exported_read_only_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The contract check compares the full catalog even when SNOWFLAKE_MCP_READONLY is exported."""
    monkeypatch.setenv("SNOWFLAKE_MCP_READONLY", "1")
    assert check_tool_contract.verify_contract() == 0
