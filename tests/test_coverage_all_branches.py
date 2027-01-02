"""Comprehensive branch and error coverage for 100% test coverage."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastmcp.exceptions import ToolError

from snowflake_mcp.cli import main as cli_main
from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import SnowflakeClient
from snowflake_mcp.errors import SafetyViolationError
from snowflake_mcp.server import create_server


@pytest.fixture
def mock_client() -> SnowflakeClient:
    cfg = SnowflakeConfig(account="test_acc", user="test_user", warehouse="WH", database="DB", schema="PUBLIC")
    client = SnowflakeClient(config=cfg)
    client.execute_query = MagicMock(
        return_value={
            "status": "success",
            "data": [{"result": 1, "name": "TEST", "total_rows": 10, "database_name": "DB", "schema_name": "PUBLIC"}],
            "columns": ["result"],
        }
    )
    client.switch_connection = MagicMock(return_value=cfg)  # type: ignore[method-assign]
    client.config.token = "pat-dummy"
    client.rest_transport = httpx.MockTransport(lambda _request: httpx.Response(200, json={"ok": True}))
    return client


@pytest.fixture
def mock_readonly_client() -> SnowflakeClient:
    cfg = SnowflakeConfig(account="test_acc", user="test_user", read_only=True)
    client = SnowflakeClient(config=cfg)
    client.execute_query = MagicMock(return_value={"status": "success", "data": []})
    client.switch_connection = MagicMock(return_value=cfg)  # type: ignore[method-assign]
    return client


@pytest.fixture
def mock_error_client() -> SnowflakeClient:
    cfg = SnowflakeConfig(account="test_acc", user="test_user")
    client = SnowflakeClient(config=cfg)
    client.execute_query = MagicMock(side_effect=Exception("Database error triggered"))
    return client


@pytest.mark.asyncio
async def test_all_tools_success_and_error_branches(
    mock_client: SnowflakeClient, mock_error_client: SnowflakeClient, mock_readonly_client: SnowflakeClient
) -> None:
    """Invoke all 128 tools with standard, error, and read-only clients to hit 100% branch paths."""
    server_ok = create_server(client=mock_client)
    server_err = create_server(client=mock_error_client)
    server_ro = create_server(client=mock_readonly_client)

    tools_ok = server_ok._tool_manager._tools
    tools_err = server_err._tool_manager._tools
    tools_ro = server_ro._tool_manager._tools

    import typing

    for name, tool in tools_ok.items():
        fn = tool.fn
        sig = inspect.signature(fn)
        type_hints = typing.get_type_hints(fn) if hasattr(fn, "__annotations__") else {}
        args_kwargs = {}
        for p_name, param in sig.parameters.items():
            hint = type_hints.get(p_name, param.annotation)
            hint_str = str(hint)
            if p_name == "set_properties":
                args_kwargs[p_name] = {"COMMENT": "note"}
            elif p_name == "api_integration":
                args_kwargs[p_name] = "PYPI_INTEGRATION"
            elif p_name == "api_aws_role_arn":
                args_kwargs[p_name] = "arn:aws:iam::123456789012:role/demo"
            elif p_name == "from_last":
                args_kwargs[p_name] = True
            elif param.default is not inspect.Parameter.empty:
                # Use default or set confirm=True for destructive tools
                args_kwargs[p_name] = True if "confirm" in p_name else param.default
            elif p_name == "query":
                args_kwargs[p_name] = "SELECT 1"
            elif p_name in ("size", "warehouse_size", "target_size"):
                args_kwargs[p_name] = "X-SMALL"
            elif p_name in ("connection_name", "conn_name"):
                args_kwargs[p_name] = "trial"
            elif p_name == "target_lag":
                args_kwargs[p_name] = "1 hour"
            elif p_name == "edition":
                args_kwargs[p_name] = "ENTERPRISE"
            elif p_name == "catalog_kind":
                args_kwargs[p_name] = "GLUE"
            elif p_name == "api_provider":
                args_kwargs[p_name] = "aws_api_gateway"
            elif p_name == "repository_type":
                args_kwargs[p_name] = "PYPI"
            elif p_name == "source":
                args_kwargs[p_name] = "snow://workspace/demo"
            elif p_name in {"object_type", "object_domain"}:
                args_kwargs[p_name] = "TABLE"
            elif p_name == "grantee_kind":
                args_kwargs[p_name] = "ROLE"
            elif p_name == "scope_kind":
                args_kwargs[p_name] = "SCHEMA"
            elif p_name == "returns":
                args_kwargs[p_name] = "NUMBER"
            elif p_name == "arguments" and "str" in hint_str:
                args_kwargs[p_name] = "x NUMBER"
            elif p_name == "set_properties":
                args_kwargs[p_name] = {"COMMENT": "note"} if "service" in name else {"DISABLED": True}
            elif "list" in hint_str or "List" in hint_str:
                if p_name == "privileges":
                    args_kwargs[p_name] = ["SELECT"]
                elif p_name == "accounts":
                    args_kwargs[p_name] = ["org.acct"]
                elif p_name == "columns":
                    args_kwargs[p_name] = ["ID NUMBER"]
                elif p_name == "attributes":
                    args_kwargs[p_name] = ["TITLE"]
                elif p_name == "api_allowed_prefixes":
                    args_kwargs[p_name] = ["https://example.com"]
                else:
                    args_kwargs[p_name] = ["test"]
            elif "dict" in hint_str or "Dict" in hint_str:
                args_kwargs[p_name] = {"prompt": "hi"}
            elif hint in (str, "str") or "str" in hint_str:
                args_kwargs[p_name] = "test_val"
            elif hint in (int, "int") or "int" in hint_str:
                args_kwargs[p_name] = 10
            elif hint in (bool, "bool") or "bool" in hint_str:
                args_kwargs[p_name] = True
            else:
                args_kwargs[p_name] = "test"

        # 1. Normal execution
        res_ok = await fn(**args_kwargs)
        assert isinstance(res_ok, dict), f"Tool {name} did not return dict: {res_ok}"
        assert (
            res_ok.get("status")
            in (
                "success",
                "ok",
                "requires_confirmation",
                "partial",
            )
            or "data" in res_ok
        ), f"Tool {name} unexpected ok status: {res_ok}"

        # 2. Error branch execution
        fn_err = tools_err[name].fn
        try:
            res_err = await fn_err(**args_kwargs)
        except ToolError as exc:  # failed steps are isError results (#35); the text is the JSON payload
            res_err = json.loads(str(exc))
        assert isinstance(res_err, dict), f"Tool {name} error branch did not return dict: {res_err}"
        assert (
            res_err.get("status")
            in (
                "error",
                "failed",
                "requires_confirmation",
                "success",
            )
            or "error" in res_err
        ), f"Tool {name} unexpected error status: {res_err}"

        # 3. Readonly execution
        fn_ro = tools_ro[name].fn
        try:
            res_ro = await fn_ro(**args_kwargs)
        except SafetyViolationError:
            continue
        except ToolError as exc:  # tool execution errors are isError results; the text is the JSON payload
            res_ro = json.loads(str(exc))
        assert isinstance(res_ro, dict), f"Tool {name} readonly branch did not return dict: {res_ro}"
        assert (
            res_ro.get("status")
            in (
                "success",
                "ok",
                "error",
                "requires_confirmation",
                "partial",
            )
            or "error" in res_ro
            or "data" in res_ro
        ), f"Tool {name} unexpected ro status: {res_ro}"


@pytest.mark.asyncio
async def test_specific_branch_conditions(mock_client: SnowflakeClient) -> None:
    """Cover specific parameter combinations, fallback logic, and safety gates."""
    server = create_server(client=mock_client)
    tools = server._tool_manager._tools

    # 1. Destructive safety gating without confirmation
    gated_tools = [
        "databases_drop_database",
        "schemas_drop_schema",
        "tables_drop_table",
        "tables_truncate_table",
        "warehouses_drop_warehouse",
        "stages_drop_stage",
        "tasks_drop_task",
        "alerts_drop_alert",
        "pipes_drop_pipe",
        "streams_drop_stream",
        "governance_drop_role",
    ]
    for t_name in gated_tools:
        sig = inspect.signature(tools[t_name].fn)
        dummy_args = {p: "TEST" if p != "confirm" else False for p in sig.parameters}
        with pytest.raises(SafetyViolationError, match="confirm=True"):
            await tools[t_name].fn(**dummy_args)

    await tools["databases_list_databases"].fn(pattern="TEST%")
    await tools["schemas_list_schemas"].fn(database="TEST_DB", pattern="PUBLIC%")
    await tools["tables_list_tables"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="T%")
    await tools["tables_list_views"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="V%")
    await tools["warehouses_list_warehouses"].fn(pattern="WH%")
    await tools["stages_list_stages"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="ST%")
    await tools["tasks_list_tasks"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="TSK%")
    await tools["streams_list_streams"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="STR%")
    await tools["pipes_list_pipes"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="P%")
    await tools["alerts_list_alerts"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="A%")
    await tools["tags_list_tags"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="TG%")
    # The mocked row is in DB.PUBLIC, so a TEST_DB lookup is not-found.
    for schema in ("PUBLIC", None):
        with pytest.raises(ToolError, match="does not exist"):
            await tools["tags_describe_tag"].fn(tag_name="TG", database="TEST_DB", schema_name=schema)
    await tools["programmability_list_functions"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="F%")
    await tools["programmability_list_procedures"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="P%")
    await tools["programmability_list_secrets"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="S%")
    await tools["programmability_list_sequences"].fn(database="TEST_DB", schema_name="PUBLIC", pattern="SEQ%")
    await tools["programmability_list_integrations"].fn(pattern="INT%")

    # 3. Recipes branches
    await tools["recipes_inspect_table_with_sample"].fn(table_name="TEST_DB.PUBLIC.USERS")
    await tools["recipes_profile_table"].fn(table_name="TEST_DB.PUBLIC.USERS")
    await tools["recipes_discover_schema_lineage"].fn(database="TEST_DB", schema_name="PUBLIC")
    await tools["recipes_export_query_to_stage"].fn(query="SELECT 1", stage_location="my_stage")
    await tools["recipes_clone_table_recipe"].fn(
        source_table="SRC", target_table="TGT", at_or_before="AT(OFFSET => -60)"
    )


def test_connection_internals(tmp_path: Path) -> None:
    """Test connection creation, key loading, and error handling."""
    # 1. Raw private key bytes
    raw_key = (
        "-----BEGIN PRIVATE KEY-----\n"
        "MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQg4q65v2i3F8J9U8j1\n"
        "v2w4s9x7p6L0j1v2w4s9x7p6L0ihRANCAARf31a2b3c4d5e6f7a8b9c0d1e2f3a4\n"
        "b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1\n"
        "-----END PRIVATE KEY-----"
    )
    cfg_raw = SnowflakeConfig(account="acc", user="usr", private_key_raw=raw_key)
    client_raw = SnowflakeClient(config=cfg_raw)
    with pytest.raises(Exception):
        client_raw._load_private_key_bytes()

    # 2. Key file path
    k_file = tmp_path / "key.p8"
    k_file.write_text(raw_key)
    cfg_file = SnowflakeConfig(account="acc", user="usr", private_key_path=str(k_file))
    client_file = SnowflakeClient(config=cfg_file)
    with pytest.raises(Exception):
        client_file._load_private_key_bytes()

    # 3. Connection execution mock
    with patch("snowflake.connector.connect") as mock_conn:
        mock_cursor = MagicMock()
        mock_cursor.fetchmany.return_value = [{"id": 1, "name": "test"}]
        mock_cursor.rowcount = 1
        mock_cursor.sfqid = "qid-123"
        mock_cursor.description = [("id",), ("name",)]
        mock_conn.return_value.cursor.return_value = mock_cursor

        cfg = SnowflakeConfig(account="acc", user="usr", password="pwd", warehouse="WH", database="DB", schema="PUBLIC")
        client = SnowflakeClient(config=cfg)
        res = client.execute_query("SELECT 1")
        assert res["row_count"] == 1


def test_cli_parsing() -> None:
    """Test CLI execution and arguments."""
    with patch("sys.argv", ["snowflake-mcp", "--help"]):
        with pytest.raises(SystemExit):
            cli_main()

    with patch("sys.argv", ["snowflake-mcp", "--version"]):
        with pytest.raises(SystemExit):
            cli_main()


def test_handle_shutdown() -> None:
    from snowflake_mcp.cli import _handle_shutdown

    with patch("sys.exit"):
        _handle_shutdown(15, None)


def test_init_wizard_no_profiles(capsys: pytest.CaptureFixture[str]) -> None:
    from snowflake_mcp.cli import run_init_wizard

    with patch("snowflake_mcp.cli.SnowflakeConfig.list_available_connections", return_value=[]):
        with pytest.raises(SystemExit) as exc:
            run_init_wizard()
        assert exc.value.code == 0
        assert "No ~/.snowflake/connections.toml file found" in capsys.readouterr().out


def test_init_wizard_recommends_pat_or_key_pair_before_password(capsys: pytest.CaptureFixture[str]) -> None:
    """The no-profile --init hint names the recommended PAT / key-pair options before SNOWFLAKE_PASSWORD."""
    from snowflake_mcp.cli import run_init_wizard

    with patch("snowflake_mcp.cli.SnowflakeConfig.list_available_connections", return_value=[]):
        with pytest.raises(SystemExit):
            run_init_wizard()
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip().startswith("or set environment variables:")]
    assert len(lines) == 1
    line = lines[0]
    password_at = line.index("SNOWFLAKE_PASSWORD")
    for recommended in ("SNOWFLAKE_TOKEN", "SNOWFLAKE_PRIVATE_KEY_PATH", "SNOWFLAKE_PRIVATE_KEY_RAW"):
        assert line.index(recommended) < password_at, f"{recommended} should be named before SNOWFLAKE_PASSWORD"
    assert "recommended" in line
    assert "fallback" in line


def test_server_json_password_description_recommends_pat_or_key_pair() -> None:
    """The registry SNOWFLAKE_PASSWORD description presents PAT / key-pair as recommended, password as fallback."""
    root = Path(__file__).resolve().parents[1]
    server = json.loads((root / "server.json").read_text(encoding="utf-8"))
    env_vars = {var["name"]: var for var in server["packages"][0]["environmentVariables"]}
    for name in ("SNOWFLAKE_TOKEN", "SNOWFLAKE_PRIVATE_KEY_PATH", "SNOWFLAKE_PRIVATE_KEY_RAW"):
        assert name in env_vars, f"{name} missing from server.json"
    desc = env_vars["SNOWFLAKE_PASSWORD"]["description"]
    assert "recommended" in desc
    assert "fallback" in desc
    for recommended in ("SNOWFLAKE_TOKEN", "SNOWFLAKE_PRIVATE_KEY_PATH", "SNOWFLAKE_PRIVATE_KEY_RAW"):
        assert recommended in desc
