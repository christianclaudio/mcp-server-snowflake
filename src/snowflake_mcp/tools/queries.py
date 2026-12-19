"""SQL query execution, EXPLAIN plan, operator stats, and transaction management tools."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, cast

from fastmcp import Context, FastMCP
from fastmcp.apps import UI_EXTENSION_ID
from fastmcp.tools.base import ToolResult, default_serializer
from mcp.types import TextContent
from prefab_ui import PrefabApp
from prefab_ui.components import Column, DataTable, DataTableColumn
from prefab_ui.components.charts import BarChart, ChartSeries

from snowflake_mcp.connection import (
    SnowflakeClient,
    enforce_caller_read_only_sql,
    enforce_read_only_sql,
    quote_literal,
    read_only_enabled,
)
from snowflake_mcp.errors import SafetyViolationError, redact_error_payload, status_error

# SYSTEM$CANCEL_QUERY answers with a successful row in both cases below, matched case-insensitively.
# Not running (unknown, already finished, or not visible): the documented `!abort` example at
# https://docs.snowflake.com/en/developer-guide/snowflake-cli/sql/execute-sql
_CANCEL_NOT_EXECUTING_MARK = "identified sql statement is not currently executing"
# Cancelled: ``query [<id>] terminated.`` at
# https://docs.snowflake.com/en/sql-reference/functions/system_cancel_query
_CANCEL_DONE_MARK = "terminated."


def _cancel_result(query_id: str, rows: Any) -> dict[str, Any]:
    """The ``queries_cancel_query`` success payload with ``cancelled`` added.

    Every value of every row is read (lower-cased), with the same guards as ``drop_result``:

    - a not-executing reply gives ``cancelled: false`` and a ``message`` that nothing was
      cancelled, since an id that is unknown, already finished, or not visible to this role
      is not running (the end state the caller asked for);
    - otherwise a ``terminated.`` reply gives ``cancelled: true``;
    - otherwise (no rows, or a reply not recognized) ``cancelled`` is ``None``, never a guess.

    The result stays a success either way.
    """
    replies = (
        [str(v).lower() for row in rows if isinstance(row, dict) for v in row.values()]
        if isinstance(rows, list)
        else []
    )
    result: dict[str, Any] = {"status": "success", "query_id": query_id, "result": rows}
    if any(_CANCEL_NOT_EXECUTING_MARK in reply for reply in replies):
        message = (
            f"Query {query_id} is not currently executing: unknown, already finished, or not visible "
            "to this role. Nothing was cancelled."
        )
        return {**result, "cancelled": False, "message": message}
    if any(_CANCEL_DONE_MARK in reply for reply in replies):
        return {**result, "cancelled": True}
    return {**result, "cancelled": None}


APP_MIME_TYPE = "text/html;profile=mcp-app"


def _client_wants_query_view(ctx: Context | None) -> bool:
    """True when the client advertised MCP Apps and the HTML app MIME type.

    ``client_extension_settings`` reads this request's ``_meta``. When that is
    absent, the session capabilities are the same source ``client_supports_extension``
    uses, including a handshake that is not repeated on the request.
    """
    if ctx is None:
        return False
    # A direct call can forward the injected default, which is the dependency
    # object rather than a Context. That is the same as no client.
    supports_extension = getattr(ctx, "client_supports_extension", None)
    if not callable(supports_extension) or not supports_extension(UI_EXTENSION_ID):
        return False
    settings: Any = ctx.client_extension_settings(UI_EXTENSION_ID)
    if settings is None:
        try:
            caps = ctx.session.client_capabilities
        except RuntimeError:
            return False
        extensions: Any = None
        if caps is not None:
            extensions = caps.extensions or (caps.model_extra or {}).get("extensions")
        settings = extensions.get(UI_EXTENSION_ID) if isinstance(extensions, dict) else None
    if not isinstance(settings, dict):
        return False
    mime_types = settings.get("mimeTypes")
    return isinstance(mime_types, list | tuple) and APP_MIME_TYPE in mime_types


def _is_numeric_column(rows: list[Any], name: str) -> bool:
    """A column with at least one non-null value, all of them int or float and not bool."""
    seen = False
    for row in rows:
        value = row.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        seen = True
    return seen


def _chart_columns(res: dict[str, Any]) -> tuple[str, str] | None:
    """Return ``(label, numeric)`` when the result is a two-column chart, else None."""
    columns = res["columns"]
    rows = res["data"]
    if len(columns) != 2 or not rows:
        return None
    numeric = [column for column in columns if _is_numeric_column(rows, column)]
    if len(numeric) != 1:
        return None
    label = columns[0] if columns[1] == numeric[0] else columns[1]
    return label, numeric[0]


def _is_error_column(column: Any) -> bool:
    """True for the keys ``redact_error_payload`` treats as handler exceptions."""
    return isinstance(column, str) and (column in {"error", "restore_error", "warning"} or column.endswith("_error"))


_BINARY_TYPES = (bytes, bytearray, memoryview)


def _decode_binary(value: bytes | bytearray | memoryview) -> str:
    """Decode a binary value as UTF-8, replacing undecodable bytes."""
    raw = value.tobytes() if isinstance(value, memoryview) else bytes(value)
    return raw.decode("utf-8", errors="replace")


def _normalize_view_value(value: Any) -> Any:
    """Copy ``value``, decoding nested binary values and binary dict keys as UTF-8.

    ``redact_error_payload`` only rewrites strings, so a nested ``bytes``,
    ``bytearray``, or ``memoryview`` under an error key would otherwise survive
    unchanged. The walk builds new dicts, lists, and tuples and leaves ``value``
    untouched.
    """
    if isinstance(value, _BINARY_TYPES):
        return _decode_binary(value)
    if isinstance(value, dict):
        normalized: dict[Any, Any] = {}
        for key, item in value.items():
            new_key = _decode_binary(key) if isinstance(key, _BINARY_TYPES) else key
            normalized[new_key] = _normalize_view_value(item)
        return normalized
    if isinstance(value, list):
        return [_normalize_view_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_normalize_view_value(item) for item in value)
    return value


def _json_default(value: Any) -> str:
    """Serialize date, time, and Decimal leaves; reject every other unsupported type."""
    if isinstance(value, (date, datetime, time, Decimal)):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _view_cell(column: Any, value: Any) -> Any:
    """A cell the renderer can show without evaluating it.

    Error-keyed columns (``error``, ``restore_error``, ``warning``, ``*_error``) are
    redacted by name. A dict or list is then passed through ``redact_error_payload``
    before it is serialized, whatever the column is called: a nested ``status ==
    "error"`` object, a nested ``error`` key, or a list of those would otherwise
    survive inside the JSON string. Nested binary values and binary dict keys are
    decoded as UTF-8 first so redaction sees strings. The view copy uses ``c0``..``cN``,
    and the middleware does not parse those strings. Dict and list cells become JSON
    strings because prefab-ui 0.22.0's DataTable renders an object whose ``type`` is a
    string as a component (``q1t``, then ``b && q1t(t) ? b(t) : ...``), and that
    component can carry ``onMount`` actions.
    """
    if isinstance(column, _BINARY_TYPES):
        column = _decode_binary(column)
    value = _normalize_view_value(value)
    if _is_error_column(column):
        redacted = redact_error_payload({column: value})
        if isinstance(redacted, dict) and column in redacted:
            value = redacted[column]
    if isinstance(value, (dict, list)):
        value = redact_error_payload(value)
        return json.dumps(value, ensure_ascii=False, default=_json_default)
    return value


def _view_rows(columns: list[Any], rows: list[Any]) -> list[dict[str, Any]]:
    """One dict per returned row, addressed by ``c0``..``cN`` instead of the SQL alias.

    The rows are copied from ``redact_error_payload(rows)``, the same walk the
    middleware applies to ``data``, so the view copy and the result rows agree.
    ``_view_cell`` redacts again before serializing a dict or list, which is
    idempotent on an already-redacted value.
    """
    redacted_rows = cast(list[Any], redact_error_payload(rows))
    return [
        {f"c{index}": _view_cell(column, row.get(column)) for index, column in enumerate(columns)}
        for row in redacted_rows
    ]


def _query_view(res: dict[str, Any]) -> tuple[Column, dict[str, Any]]:
    """A sortable table of the returned rows, with a bar chart above it when the rule holds.

    Rows, headers, and the chart series label are single ``{{ ref }}`` props.
    prefab-ui 0.22.0 ``sv`` calls ``g$t`` first: that returns the inner expression
    only when the whole string is one ``{{ ... }}`` and the inside has no further
    braces. ``sv`` then returns ``f$t``'s value unchanged, not ``String(value)``,
    so the state value is not interpolated again. A mixed string is concatenated
    and stringified. Column keys stay ``cI`` because ``accessorKey`` splits on ``.``.
    """
    columns = list(res["columns"])
    state: dict[str, Any] = {"q_rows": _view_rows(columns, list(res["data"]))}
    for index, column in enumerate(columns):
        state[f"q_h{index}"] = column
    children: list[Any] = []
    axes = _chart_columns(res)
    if axes is not None:
        label, numeric = axes
        label_index = columns.index(label)
        numeric_index = columns.index(numeric)
        children.append(
            BarChart(
                data="{{ q_rows }}",
                series=[ChartSeries(dataKey=f"c{numeric_index}", label=f"{{{{ q_h{numeric_index} }}}}")],
                xAxis=f"c{label_index}",
            )
        )
    children.append(
        DataTable(
            columns=[
                DataTableColumn(key=f"c{index}", header=f"{{{{ q_h{index} }}}}", sortable=True)
                for index in range(len(columns))
            ],
            rows="{{ q_rows }}",
        )
    )
    return Column(children=children), state


def _query_tool_result(res: dict[str, Any]) -> ToolResult:
    """Apps result: the same text as today, and the result dict merged over the Prefab envelope."""
    view, state = _query_view(res)
    envelope = PrefabApp(view=view, state=state).to_json()
    return ToolResult(
        content=[TextContent(type="text", text=default_serializer(res))],
        structured_content={**envelope, **res},
    )


def register_query_tools(mcp: FastMCP, client: SnowflakeClient) -> None:
    """Register query execution and management tools."""

    @mcp.tool(
        name="query",
        description="Execute a SQL SELECT or read-only query on Snowflake and return structured rows with metadata.",
        app=True,
    )
    async def snowflake_query(
        query: str,
        max_rows: int | None = 100,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Execute a read-only SQL query."""
        enforce_caller_read_only_sql(query, tool="queries_query")

        try:
            res = client.execute_query(query, max_rows=max_rows)
            res["status"] = "success"
            if _client_wants_query_view(ctx):
                return cast(dict[str, Any], _query_tool_result(res))
            return res
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="execute_dml",
        description="Execute a data modification SQL statement (INSERT, UPDATE, DELETE, MERGE, CREATE). Requires confirmation.",
    )
    async def snowflake_execute_dml(
        statement: str,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Execute a DML/DDL statement."""
        enforce_read_only_sql(client.config, statement, tool="queries_execute_dml")
        if read_only_enabled(client.config):
            raise SafetyViolationError(
                "Operation denied: Server is running in read-only mode (SNOWFLAKE_MCP_READONLY=1)."
            )
        if not confirm:
            message = "Destructive: To execute this DML statement, set confirm=True."
            raise SafetyViolationError(message, status="requires_confirmation")
        try:
            res = client.execute_query(statement)
            res["status"] = "success"
            return res
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="cancel_query",
        description="Cancel an active running Snowflake query by its Query ID. Requires confirmation.",
    )
    async def snowflake_cancel_query(
        query_id: str,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Cancel a running query."""
        if client.config.read_only:
            raise SafetyViolationError("Denied in read-only mode.")
        if not confirm:
            message = f"Destructive: To cancel query '{query_id}', set confirm=True."
            raise SafetyViolationError(message, status="requires_confirmation")
        try:
            cancel_sql = f"SELECT SYSTEM$CANCEL_QUERY({quote_literal(query_id)})"
            res = client.execute_query(cancel_sql)
            return _cancel_result(query_id, res.get("data"))
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="get_query_history",
        description="Retrieve recent query execution history for the current account/user.",
    )
    async def snowflake_get_query_history(
        limit: int = 20,
    ) -> dict[str, Any]:
        """Get recent query history via SNOWFLAKE.INFORMATION_SCHEMA.QUERY_HISTORY_BY_USER."""
        safe_limit = max(1, min(limit, 100))
        try:
            # The Information Schema table function, called by its fully qualified name.
            history_sql = (
                f"SELECT query_id, query_text, database_name, schema_name, "
                f"warehouse_name, execution_status, error_message, start_time, end_time, total_elapsed_time "
                f"FROM TABLE(SNOWFLAKE.INFORMATION_SCHEMA.QUERY_HISTORY_BY_USER(RESULT_LIMIT => {safe_limit})) "
                f"ORDER BY start_time DESC"
            )
            res = client.execute_query(history_sql, max_rows=safe_limit)
            res["status"] = "success"
            return res
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="get_query_plan",
        description="Generate the EXPLAIN execution plan for a SQL query without executing it.",
    )
    async def snowflake_get_query_plan(
        query: str,
    ) -> dict[str, Any]:
        """Get query explain plan."""
        enforce_caller_read_only_sql(query, tool="queries_get_query_plan")
        try:
            sql = f"EXPLAIN {query}"
            res = client.execute_query(sql)
            return {"status": "success", "query_plan": res.get("data", [])}
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="get_query_operator_stats",
        description="Retrieve operator-level execution statistics and profiling data for a past Query ID.",
    )
    async def snowflake_get_query_operator_stats(
        query_id: str,
    ) -> dict[str, Any]:
        """Get query operator statistics via GET_QUERY_OPERATOR_STATS."""
        try:
            sql = f"SELECT * FROM TABLE(GET_QUERY_OPERATOR_STATS({quote_literal(query_id)}))"
            res = client.execute_query(sql)
            return {"status": "success", "query_id": query_id, "operator_stats": res.get("data", [])}
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="begin_transaction",
        description="Begin an explicit transaction on the active session.",
    )
    async def snowflake_begin_transaction() -> dict[str, Any]:
        """Begin transaction."""
        if client.config.read_only:
            raise SafetyViolationError("Denied in read-only mode.")
        try:
            res = client.execute_query("BEGIN")
            return {"status": "success", "result": res.get("data")}
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="commit_transaction",
        description="Commit the current active transaction on the session.",
    )
    async def snowflake_commit_transaction() -> dict[str, Any]:
        """Commit transaction."""
        if client.config.read_only:
            raise SafetyViolationError("Denied in read-only mode.")
        try:
            res = client.execute_query("COMMIT")
            return {"status": "success", "result": res.get("data")}
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="rollback_transaction",
        description="Rollback the current active transaction on the session. Requires confirmation.",
    )
    async def snowflake_rollback_transaction(confirm: bool = False) -> dict[str, Any]:
        """Rollback transaction."""
        if client.config.read_only:
            raise SafetyViolationError("Denied in read-only mode.")
        if not confirm:
            message = "Destructive: To roll back the current transaction, set confirm=True."
            raise SafetyViolationError(message, status="requires_confirmation")
        try:
            res = client.execute_query("ROLLBACK")
            return {"status": "success", "result": res.get("data")}
        except Exception as e:
            failure = status_error(e)
        raise failure from None
