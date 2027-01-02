"""Offline checks for the Jan 1 live-test findings. No network."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import SnowflakeClient
from snowflake_mcp.errors import MASK, register_identity
from snowflake_mcp.server import create_server
from snowflake_mcp.tools.cortex_gap import (
    _agent_error_code,
    _agent_payload,
    _error_entry,
    _raise_agent_run_error,
    _raise_semantic_model_sse_error,
    _sse_events,
)
from snowflake_mcp.tools.recipes import _normalize_export_file_format

_AGENT_ERROR = {
    "code": "399513",
    "message": "The agent does not exist or access is not authorized.",
    "request_id": "req-399513",
    "error_code": "399513",
}
_LIVE_SSE = (
    "event: response\n"
    'data: {"json_proto":{"errors":[{"message":"No valid source provided to generate semantic model.",'
    '"code":"BAD_REQUEST"}],"extensions":{"request_id":"req-fast-gen"}}}\n'
    "\n"
    "event: done\n"
    "data: done\n"
)
_COPY_DOCS = "https://docs.snowflake.com/en/sql-reference/sql/copy-into-location"
_VERIFIED_DOCS = "https://docs.snowflake.com/en/user-guide/views-semantic/verified-query-suggestions"
_OPT_DOCS = "https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/analyst-optimization"
_UNDOCUMENTED = "Snowflake does not publicly document the request body."
_NOTEBOOK_ARGS = {"notebook_name": "N", "database": "DB", "schema_name": "SCH"}


class _Rest:
    """MockTransport handler that records every request and can return SSE text."""

    def __init__(self, body: Any = None, status: int = 200) -> None:
        self.requests: list[httpx.Request] = []
        self.body = {"ok": True} if body is None else body
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.body, (dict, list)):
            return httpx.Response(self.status, json=self.body)
        return httpx.Response(self.status, text=str(self.body))


def _client(*, rest: _Rest | None = None, **overrides: Any) -> tuple[SnowflakeClient, dict[str, Any], _Rest]:
    config = SnowflakeConfig(account="acc", user="usr", database="DB", schema_name="SCH", read_only=False)
    for key, value in overrides.items():
        setattr(config, key, value)
    client = SnowflakeClient(config=config)
    client.execute_query = MagicMock(return_value={"data": [{"name": "OK"}], "columns": ["name"]})  # type: ignore[method-assign]
    client.config.token = "pat-dummy"
    handler = rest or _Rest()
    client.rest_transport = httpx.MockTransport(handler)
    tools = create_server(client=client)._tool_manager._tools  # type: ignore[attr-defined]
    return client, tools, handler


def _sql(client: SnowflakeClient) -> str:
    return str(client.execute_query.call_args.args[0])  # type: ignore[attr-defined]


def _query(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(urlparse(str(request.url)).query)


# ---------------------------------------------------------------------------
# 1. cortex_run_agent
# ---------------------------------------------------------------------------


def test_agent_payload_and_error_code_helpers() -> None:
    assert _agent_payload("nope") is None
    assert _agent_payload({"RESPONSE": {"error_code": "1"}}) == {"error_code": "1"}
    assert _agent_payload({"response": json.dumps({"message": "ok"})}) == {"message": "ok"}
    assert _agent_payload({"RESPONSE": "not-json"}) is None
    assert _agent_payload({"RESPONSE": json.dumps(["x"])}) is None
    assert _agent_payload({"RESPONSE": 3}) is None
    assert _agent_error_code(True) is None
    assert _agent_error_code("") is None
    assert _agent_error_code(1.5) is None
    assert _agent_error_code("399513") == "399513"
    assert _agent_error_code(399513) == "399513"
    _raise_agent_run_error(None)
    _raise_agent_run_error([{"RESPONSE": json.dumps({"warnings": [{"code": "399569"}]})}])
    _raise_agent_run_error([{"RESPONSE": json.dumps({"status": "in_progress"})}])
    _raise_agent_run_error(
        [{"RESPONSE": json.dumps({"messages": [{"error": {"error_code": "1", "message": "nested"}}]})}]
    )
    _raise_agent_run_error([{"RESPONSE": "plain text"}])
    _raise_agent_run_error([{"name": "OK"}])
    _raise_agent_run_error(["row"])
    with pytest.raises(ToolError, match="399513"):
        _raise_agent_run_error([{"RESPONSE": json.dumps(_AGENT_ERROR)}])
    with pytest.raises(ToolError, match="399513"):
        _raise_agent_run_error([{"response": _AGENT_ERROR}])
    with pytest.raises(ToolError) as missing_id:
        _raise_agent_run_error([{"RESPONSE": {"error_code": 399513, "message": "gone", "request_id": None}}])
    assert "request_id" not in json.loads(str(missing_id.value))
    _raise_agent_run_error([{"RESPONSE": {"error_code": "399513", "message": 1}}])
    _raise_agent_run_error([{"RESPONSE": {"error_code": False, "message": "nope"}}])


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [json.dumps(_AGENT_ERROR), _AGENT_ERROR])
async def test_run_agent_embedded_error_is_a_single_tool_error(payload: object) -> None:
    client, _tools, _rest = _client()
    client.execute_query.return_value = {"data": [{"RESPONSE": payload}]}  # type: ignore[attr-defined]
    async with Client(create_server(client=client)) as mcp_client:
        res = await mcp_client.call_tool(
            "cortex_run_agent",
            {"agent_name": "A", "request": {"prompt": "hi"}},
            raise_on_error=False,
        )
    assert res.is_error
    body = json.loads(res.content[0].text)
    assert body == {
        "status": "error",
        "error": "399513: The agent does not exist or access is not authorized.",
        "request_id": "req-399513",
    }
    assert "status" not in body["error"]


@pytest.mark.asyncio
async def test_run_agent_redacts_secrets_and_identities() -> None:
    register_identity("MockUser7", "MockAcct9")
    secret_message = "token Bearer sk-live-0123456789abcdef for MockUser7 on MockAcct9"
    client, tools, _rest = _client()
    client.execute_query.return_value = {  # type: ignore[attr-defined]
        "data": [{"RESPONSE": json.dumps({"error_code": "399513", "message": secret_message})}]
    }
    with pytest.raises(ToolError) as caught:
        await tools["cortex_run_agent"].fn("A", {"prompt": "hi"})
    text = str(caught.value)
    assert "sk-live-0123456789abcdef" not in text
    assert "MockUser7" not in text
    assert "MockAcct9" not in text
    assert MASK in text


@pytest.mark.asyncio
async def test_run_agent_preserves_success_warnings_nested_and_generic_rows() -> None:
    client, tools, _rest = _client()
    assistant = {
        "messages": [{"role": "assistant", "content": [{"type": "text", "text": "hello"}]}],
        "warnings": [{"code": "399569", "message": "non-fatal"}],
    }
    for row in (
        {"RESPONSE": json.dumps(assistant)},
        {"RESPONSE": json.dumps({"status": "in_progress", "message": "working"})},
        {"RESPONSE": json.dumps({"messages": [{"error": {"error_code": "1", "message": "nested"}}]})},
        {"name": "OK"},
        {"RESPONSE": "not json"},
    ):
        client.execute_query.return_value = {"data": [row]}  # type: ignore[attr-defined]
        result = await tools["cortex_run_agent"].fn("A", {"prompt": "hi"})
        assert result["status"] == "success"
        assert result["result"] == [row]


@pytest.mark.asyncio
async def test_run_agent_connector_exception_stays_a_tool_error() -> None:
    client, tools, _rest = _client()
    client.execute_query.side_effect = RuntimeError("connector down")  # type: ignore[attr-defined]
    with pytest.raises(ToolError, match="connector down"):
        await tools["cortex_run_agent"].fn("A", {"prompt": "hi"})


# ---------------------------------------------------------------------------
# 2. cortex_generate_semantic_model
# ---------------------------------------------------------------------------


def test_sse_parser_helpers() -> None:
    events = _sse_events("event: response\ndata: one\ndata:two\n\n: comment\nid: 1\nplain\n\n")
    assert events[0] == ("response", "one\ntwo")
    crlf = _sse_events("event: response\r\ndata: a\r\n\r\nevent: done\r\ndata: done\r\n")
    assert crlf[0][0] == "response"
    cr_only = _sse_events("event: error\rdata: boom")
    assert cr_only == [("error", "boom")]
    assert _error_entry("BAD_REQUEST", "nope") == "BAD_REQUEST: nope"
    assert _error_entry("BAD_REQUEST", None) == "BAD_REQUEST"
    assert _error_entry(None, "nope") == "nope"
    assert _error_entry(None, None) == "error"
    _raise_semantic_model_sse_error(None)
    _raise_semantic_model_sse_error({"ok": True})
    _raise_semantic_model_sse_error('event: response\ndata: {"json_proto":{"errors":[]}}\n\n')
    _raise_semantic_model_sse_error('event: response\ndata: {"json_proto":{"content":"mentions BAD_REQUEST"}}\n\n')
    _raise_semantic_model_sse_error("event: response\ndata: not-json\n\n")
    _raise_semantic_model_sse_error('event: response\ndata: ["x"]\n\n')
    _raise_semantic_model_sse_error('event: response\ndata: {"json_proto":[]}\n\n')
    with pytest.raises(ToolError, match="BAD_REQUEST"):
        _raise_semantic_model_sse_error(_LIVE_SSE)
    with pytest.raises(ToolError, match="later"):
        _raise_semantic_model_sse_error(
            'event: response\ndata: {"json_proto":{"content":"ok"}}\n\n'
            'event: response\ndata: {"json_proto":{"errors":[{"code":"BAD_REQUEST","message":"later"}]}}\n\n'
        )
    with pytest.raises(ToolError, match="STREAM"):
        _raise_semantic_model_sse_error(
            'event: error\ndata: {"code":"STREAM","message":"failed","request_id":"r1"}\n\n'
        )
    with pytest.raises(ToolError, match="plain failure"):
        _raise_semantic_model_sse_error("event: error\ndata: plain failure\n\n")
    with pytest.raises(ToolError, match="error"):
        _raise_semantic_model_sse_error("event: error\n\n")
    with pytest.raises(ToolError, match="one"):
        _raise_semantic_model_sse_error(
            "event: response\n"
            'data: {"json_proto":{"errors":[{"code":"A","message":"one"},{"message":"two"},"three"]}}\n\n'
        )
    with pytest.raises(ToolError) as multi:
        _raise_semantic_model_sse_error(
            'event: error\ndata: {"code":"E1","message":"first"}\n\n'
            'event: response\ndata: {"json_proto":{"errors":[{"code":"E2","message":"second"}],'
            '"extensions":{"request_id":"rid"}}}\n\n'
        )
    payload = json.loads(str(multi.value))
    assert "E1: first" in payload["error"]
    assert "E2: second" in payload["error"]
    assert payload["request_id"] == "rid"
    with pytest.raises(ToolError) as from_error:
        _raise_semantic_model_sse_error('event: error\ndata: {"code":"E","message":"m","request_id":"from-event"}\n\n')
    assert json.loads(str(from_error.value))["request_id"] == "from-event"


@pytest.mark.asyncio
async def test_generate_semantic_model_raises_on_live_sse_and_leaves_neighbors() -> None:
    rest = _Rest(body=_LIVE_SSE)
    client, tools, handler = _client(rest=rest)
    with pytest.raises(ToolError, match="No valid source provided"):
        await tools["cortex_generate_semantic_model"].fn({"prompt": "e2e"})
    ok = await tools["cortex_suggest_verified_queries"].fn({"prompt": "e2e"})
    assert ok["status"] == "success"
    assert ok["result"] == _LIVE_SSE
    metrics = await tools["cortex_suggest_semantic_model_metrics"].fn({"prompt": "e2e"})
    assert metrics["status"] == "success"
    listed = await tools["cortex_list_semantic_model_optimizations"].fn({"prompt": "e2e"})
    assert listed["status"] == "success"
    pre = await tools["cortex_preselect_semantic_model_tables"].fn({"prompt": "e2e"})
    assert pre["status"] == "success"

    success_sse = 'event: response\ndata: {"json_proto":{"content":"model yaml"}}\n\nevent: done\ndata: done\n'
    rest_ok = _Rest(body=success_sse)
    _client_ok, tools_ok, _ = _client(rest=rest_ok)
    generated = await tools_ok["cortex_generate_semantic_model"].fn({"prompt": "build"})
    assert generated == {"status": "success", "result": success_sse}

    rest_dict = _Rest(body={"ok": True})
    _c, tools_dict, _ = _client(rest=rest_dict)
    as_dict = await tools_dict["cortex_generate_semantic_model"].fn({"prompt": "build"})
    assert as_dict == {"status": "success", "result": {"ok": True}}

    rest_empty = _Rest()

    def empty(_request: httpx.Request) -> httpx.Response:
        rest_empty.requests.append(_request)
        return httpx.Response(200, content=b"")

    client_none = SnowflakeClient(
        config=SnowflakeConfig(account="acc", user="usr", database="DB", schema_name="SCH", token="pat-dummy")
    )
    client_none.rest_transport = httpx.MockTransport(empty)
    tools_none = create_server(client=client_none)._tool_manager._tools  # type: ignore[attr-defined]
    none_result = await tools_none["cortex_generate_semantic_model"].fn({"prompt": "build"})
    assert none_result == {"status": "success", "result": None}

    rest_400 = _Rest(body={"code": "390400", "message": "bad"}, status=400)
    _c400, tools_400, _ = _client(rest=rest_400)
    with pytest.raises(ToolError, match="390400"):
        await tools_400["cortex_generate_semantic_model"].fn({"prompt": "e2e"})
    del handler


# ---------------------------------------------------------------------------
# 3. compute_services_add_notebook_live_version
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_notebook_live_version_requires_from_last_after_gates() -> None:
    client, tools, rest = _client()
    with pytest.raises(ToolError, match="confirm=True"):
        await tools["compute_services_add_notebook_live_version"].fn(**_NOTEBOOK_ARGS)
    assert rest.requests == []

    with pytest.raises(ToolError, match="from_last is required"):
        await tools["compute_services_add_notebook_live_version"].fn(**_NOTEBOOK_ARGS, confirm=True)
    with pytest.raises(ToolError, match="from_last is required"):
        await tools["compute_services_add_notebook_live_version"].fn(**_NOTEBOOK_ARGS, from_last=None, confirm=True)
    assert rest.requests == []

    with pytest.raises(ToolError, match="boolean"):
        await tools["compute_services_add_notebook_live_version"].fn(
            **_NOTEBOOK_ARGS,
            from_last="yes",
            confirm=True,  # type: ignore[arg-type]
        )
    assert rest.requests == []

    ro_client, ro_tools, ro_rest = _client(read_only=True)
    with pytest.raises(ToolError, match="read-only"):
        await ro_tools["compute_services_add_notebook_live_version"].fn(**_NOTEBOOK_ARGS, confirm=True)
    assert ro_rest.requests == []
    del client, ro_client


@pytest.mark.asyncio
@pytest.mark.parametrize("from_last", [True, False])
@pytest.mark.parametrize("comment", [None, "note"])
async def test_notebook_live_version_forwards_explicit_from_last(from_last: bool, comment: str | None) -> None:
    _client_obj, tools, rest = _client()
    kwargs: dict[str, Any] = {**_NOTEBOOK_ARGS, "from_last": from_last, "confirm": True}
    if comment is not None:
        kwargs["comment"] = comment
    result = await tools["compute_services_add_notebook_live_version"].fn(**kwargs)
    assert result["status"] == "success"
    assert len(rest.requests) == 1
    query = _query(rest.requests[0])
    assert query["fromLast"] == ["true" if from_last else "false"]
    if comment is None:
        assert "comment" not in query
    else:
        assert query["comment"] == [comment]


@pytest.mark.asyncio
async def test_notebook_live_version_schema_requires_caller_from_last() -> None:
    client, _tools, _rest = _client()
    async with Client(create_server(client=client)) as mcp_client:
        listed = {tool.name: tool for tool in await mcp_client.list_tools()}
    tool = listed["compute_services_add_notebook_live_version"]
    assert tool.description is not None
    assert "from_last is required" in tool.description
    schema = tool.input_schema
    assert schema["properties"]["from_last"]["default"] is None
    assert "Required" in schema["properties"]["from_last"]["description"]
    assert "defaults to true" not in schema["properties"]["from_last"]["description"].lower()


# ---------------------------------------------------------------------------
# 4. recipes_export_query_to_stage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_export_file_format_default_and_bare_types() -> None:
    client, tools, _rest = _client()
    exported = await tools["recipes_export_query_to_stage"].fn(query="SELECT 1", stage_location="STG")
    assert exported["status"] == "success"
    assert "FILE_FORMAT = (TYPE = PARQUET)" in _sql(client)

    cases = [
        ("CSV", "TYPE = CSV"),
        ("csv", "TYPE = CSV"),
        ("Json", "TYPE = JSON"),
        (" parquet ", "TYPE = PARQUET"),
        ("PARQUET", "TYPE = PARQUET"),
        ("json", "TYPE = JSON"),
    ]
    for given, expected in cases:
        client.execute_query.reset_mock()  # type: ignore[attr-defined]
        await tools["recipes_export_query_to_stage"].fn(
            query="SELECT 1", stage_location="@DB.SCH.STG/out", file_format=given
        )
        assert _sql(client) == (f"COPY INTO @DB.SCH.STG/out FROM (SELECT 1) FILE_FORMAT = ({expected}) HEADER = TRUE")


@pytest.mark.asyncio
async def test_export_file_format_passthrough_and_rejects() -> None:
    client, tools, _rest = _client()
    passthrough = [
        "TYPE = CSV COMPRESSION = GZIP",
        "TYPE = CSV",
        "FORMAT_NAME = 'DB.SCHEMA.MY_FORMAT'",
        "FORMAT_NAME = my_csv_format",
        "format_name = 'CSV'",
        "type = parquet",
    ]
    for given in passthrough:
        client.execute_query.reset_mock()  # type: ignore[attr-defined]
        await tools["recipes_export_query_to_stage"].fn(query="SELECT 1", stage_location="STG", file_format=given)
        assert f"FILE_FORMAT = ({given})" in _sql(client)

    for bad in ("", "   ", "AVRO", "my_csv_format", "TYPE =", "FORMAT_NAME =", "TYPE="):
        client.execute_query.reset_mock()  # type: ignore[attr-defined]
        with pytest.raises(ToolError, match="FORMAT_NAME"):
            await tools["recipes_export_query_to_stage"].fn(query="SELECT 1", stage_location="STG", file_format=bad)
        client.execute_query.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_export_file_format_validation_follows_sql_and_readonly_gates() -> None:
    client, tools, _rest = _client()
    with pytest.raises(ToolError, match="recipes_export_query_to_stage"):
        await tools["recipes_export_query_to_stage"].fn(query="DELETE FROM t", stage_location="STG", file_format="AVRO")
    client.execute_query.assert_not_called()  # type: ignore[attr-defined]

    ro, ro_tools, _ = _client(read_only=True)
    with pytest.raises(ToolError, match="read-only"):
        await ro_tools["recipes_export_query_to_stage"].fn(query="SELECT 1", stage_location="STG", file_format="AVRO")
    ro.execute_query.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_export_file_format_listed_with_default_and_docs() -> None:
    client, _tools, _rest = _client()
    async with Client(create_server(client=client)) as mcp_client:
        listed = {tool.name: tool for tool in await mcp_client.list_tools()}
    tool = listed["recipes_export_query_to_stage"]
    assert tool.description is not None
    assert _COPY_DOCS in tool.description
    assert "TYPE = PARQUET" in tool.description
    prop = tool.input_schema["properties"]["file_format"]
    assert prop["default"] == "TYPE = PARQUET"
    assert _COPY_DOCS in prop["description"]
    assert _normalize_export_file_format("TYPE = PARQUET") == "TYPE = PARQUET"


# ---------------------------------------------------------------------------
# 5. Cortex Analyst request documentation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_analyst_request_docs_and_passthrough() -> None:
    rest = _Rest(body={"ok": True})
    client, tools, handler = _client(rest=rest)
    body = {"prompt": "hi", "extra": 1}
    async with Client(create_server(client=client)) as mcp_client:
        listed = {tool.name: tool for tool in await mcp_client.list_tools()}
        expected = {
            "cortex_suggest_verified_queries": _VERIFIED_DOCS,
            "cortex_suggest_semantic_model_metrics": _VERIFIED_DOCS,
            "cortex_list_semantic_model_optimizations": _OPT_DOCS,
        }
        for name, link in expected.items():
            tool = listed[name]
            assert tool.description is not None
            assert _UNDOCUMENTED in tool.description
            assert link in tool.description
            request_schema = tool.input_schema["properties"]["request"]
            assert "request" in tool.input_schema.get("required", [])
            assert request_schema.get("type") == "object" or any(
                item.get("type") == "object" for item in request_schema.get("anyOf", [])
            )
            assert _UNDOCUMENTED in request_schema["description"]
            assert link in request_schema["description"]
            result = await mcp_client.call_tool(name, {"request": body})
            assert not result.is_error
    assert len(handler.requests) == 3
    for request in handler.requests:
        assert json.loads(request.content) == body
    verified = await tools["cortex_suggest_verified_queries"].fn(body)
    assert verified["status"] == "success"
