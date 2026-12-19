"""MCP Apps view on queries_query. Golden text and structured content were captured from main before this change."""

from __future__ import annotations

import copy
import json
import os
import re
import tomllib
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import jsonschema
import pytest
from fastmcp import Client
from fastmcp.apps import UI_EXTENSION_ID
from fastmcp.server.context import Context
from mcp.client.extension import advertise

from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import SnowflakeClient
from snowflake_mcp.errors import redact_error_payload
from snowflake_mcp.server import create_server
from snowflake_mcp.tools.queries import (
    APP_MIME_TYPE,
    _client_wants_query_view,
    _normalize_view_value,
    _view_cell,
    _view_rows,
)

TEXTS = {
    "normal_rows": '{"query_id":"q-normal","row_count":2,"returned_rows":2,"columns":["region","revenue"],"data":[{"region":"East","revenue":10},{"region":"West","revenue":20}],"has_more":false,"status":"success"}',
    "zero_rows": '{"query_id":"q-empty","row_count":0,"returned_rows":0,"columns":["region","revenue"],"data":[],"has_more":false,"status":"success"}',
    "nulls": '{"query_id":"q-nulls","row_count":2,"returned_rows":2,"columns":["name","amount"],"data":[{"name":"a","amount":null},{"name":null,"amount":3}],"has_more":false,"status":"success"}',
    "unicode_quotes": '{"query_id":"q-unicode","row_count":1,"returned_rows":1,"columns":["note"],"data":[{"note":"café '
    '\\"quote\\" \\\\ slash \\n line \\t tab"}],"has_more":false,"status":"success"}',
    "variant": '{"query_id":"q-variant","row_count":1,"returned_rows":1,"columns":["obj","arr"],"data":[{"obj":{"k":[1,"a"],"n":null},"arr":[1,{"x":"y"}]}],"has_more":false,"status":"success"}',
    "floats": '{"query_id":"q-floats","row_count":2,"returned_rows":2,"columns":["label","value"],"data":[{"label":"pi","value":0.1},{"label":"half","value":1.5}],"has_more":false,"status":"success"}',
    "negatives": '{"query_id":"q-neg","row_count":2,"returned_rows":2,"columns":["label","delta"],"data":[{"label":"loss","delta":-3},{"label":"dip","delta":-0.5}],"has_more":false,"status":"success"}',
    "has_more": '{"query_id":"q-more","row_count":50,"returned_rows":1,"columns":["id"],"data":[{"id":1}],"has_more":true,"status":"success"}',
    "redaction": '{"query_id": "q-redact", "row_count": 1, "returned_rows": 1, "columns": ["id", "error", "load_error"], '
    '"data": [{"id": 1, "error": {"password": "[REDACTED]", "detail": "bearer [REDACTED]"}, "load_error": '
    '"token=[REDACTED]"}], "has_more": false, "status": "success"}',
    "all_null_numeric": '{"query_id":"q-all-null","row_count":2,"returned_rows":2,"columns":["name","amount"],"data":[{"name":"a","amount":null},{"name":"b","amount":null}],"has_more":false,"status":"success"}',
    "bool_column": '{"query_id":"q-bool","row_count":2,"returned_rows":2,"columns":["name","active"],"data":[{"name":"a","active":true},{"name":"b","active":false}],"has_more":false,"status":"success"}',
    "two_numeric": '{"query_id":"q-two-num","row_count":1,"returned_rows":1,"columns":["width","height"],"data":[{"width":1,"height":2.5}],"has_more":false,"status":"success"}',
    "two_label": '{"query_id":"q-two-label","row_count":1,"returned_rows":1,"columns":["city","region"],"data":[{"city":"Austin","region":"South"}],"has_more":false,"status":"success"}',
    "three_columns": '{"query_id":"q-three","row_count":1,"returned_rows":1,"columns":["city","region","revenue"],"data":[{"city":"Austin","region":"South","revenue":5}],"has_more":false,"status":"success"}',
    "one_column": '{"query_id":"q-one","row_count":1,"returned_rows":1,"columns":["city"],"data":[{"city":"Austin"}],"has_more":false,"status":"success"}',
    "one_row_chart": '{"query_id":"q-one-row","row_count":1,"returned_rows":1,"columns":["quarter","revenue"],"data":[{"quarter":"Q1","revenue":4}],"has_more":false,"status":"success"}',
    "decimal": '{"query_id":"q-decimal","row_count":1,"returned_rows":1,"columns":["dec","whole","nan"],"data":[{"dec":1.5,"whole":7,"nan":null}],"has_more":false,"status":"success"}',
    "error_failure": '{"status": "error", "error": "warehouse failed"}',
    "error_write": '{"status": "error", "error": "Refused non-read-only SQL; tool \'queries_query\' only runs statements '
    'classified as read-only. Use queries_execute_dml for writes."}',
}

STRUCTURED = {
    "normal_rows": {
        "query_id": "q-normal",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["region", "revenue"],
        "data": [{"region": "East", "revenue": 10}, {"region": "West", "revenue": 20}],
        "has_more": False,
        "status": "success",
    },
    "zero_rows": {
        "query_id": "q-empty",
        "row_count": 0,
        "returned_rows": 0,
        "columns": ["region", "revenue"],
        "data": [],
        "has_more": False,
        "status": "success",
    },
    "nulls": {
        "query_id": "q-nulls",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["name", "amount"],
        "data": [{"name": "a", "amount": None}, {"name": None, "amount": 3}],
        "has_more": False,
        "status": "success",
    },
    "unicode_quotes": {
        "query_id": "q-unicode",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["note"],
        "data": [{"note": 'café "quote" \\ slash \n line \t tab'}],
        "has_more": False,
        "status": "success",
    },
    "variant": {
        "query_id": "q-variant",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["obj", "arr"],
        "data": [{"obj": {"k": [1, "a"], "n": None}, "arr": [1, {"x": "y"}]}],
        "has_more": False,
        "status": "success",
    },
    "floats": {
        "query_id": "q-floats",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["label", "value"],
        "data": [{"label": "pi", "value": 0.1}, {"label": "half", "value": 1.5}],
        "has_more": False,
        "status": "success",
    },
    "negatives": {
        "query_id": "q-neg",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["label", "delta"],
        "data": [{"label": "loss", "delta": -3}, {"label": "dip", "delta": -0.5}],
        "has_more": False,
        "status": "success",
    },
    "has_more": {
        "query_id": "q-more",
        "row_count": 50,
        "returned_rows": 1,
        "columns": ["id"],
        "data": [{"id": 1}],
        "has_more": True,
        "status": "success",
    },
    "redaction": {
        "query_id": "q-redact",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["id", "error", "load_error"],
        "data": [
            {
                "id": 1,
                "error": {"password": "[REDACTED]", "detail": "bearer [REDACTED]"},
                "load_error": "token=[REDACTED]",
            }
        ],
        "has_more": False,
        "status": "success",
    },
    "all_null_numeric": {
        "query_id": "q-all-null",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["name", "amount"],
        "data": [{"name": "a", "amount": None}, {"name": "b", "amount": None}],
        "has_more": False,
        "status": "success",
    },
    "bool_column": {
        "query_id": "q-bool",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["name", "active"],
        "data": [{"name": "a", "active": True}, {"name": "b", "active": False}],
        "has_more": False,
        "status": "success",
    },
    "two_numeric": {
        "query_id": "q-two-num",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["width", "height"],
        "data": [{"width": 1, "height": 2.5}],
        "has_more": False,
        "status": "success",
    },
    "two_label": {
        "query_id": "q-two-label",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["city", "region"],
        "data": [{"city": "Austin", "region": "South"}],
        "has_more": False,
        "status": "success",
    },
    "three_columns": {
        "query_id": "q-three",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["city", "region", "revenue"],
        "data": [{"city": "Austin", "region": "South", "revenue": 5}],
        "has_more": False,
        "status": "success",
    },
    "one_column": {
        "query_id": "q-one",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["city"],
        "data": [{"city": "Austin"}],
        "has_more": False,
        "status": "success",
    },
    "one_row_chart": {
        "query_id": "q-one-row",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["quarter", "revenue"],
        "data": [{"quarter": "Q1", "revenue": 4}],
        "has_more": False,
        "status": "success",
    },
    "decimal": {
        "query_id": "q-decimal",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["dec", "whole", "nan"],
        "data": [{"dec": 1.5, "whole": 7, "nan": None}],
        "has_more": False,
        "status": "success",
    },
    "error_failure": None,
    "error_write": None,
}


ROOT = Path(__file__).resolve().parent.parent
RENDERER_URI = re.compile(r"ui://prefab/renderer/[0-9a-f]+/renderer\.html$")
# Measured from the bundled renderer resource served for prefab-ui 0.22.0.
BUNDLED_RENDERER_BYTES = 7_062_377
ENVELOPE_KEYS = frozenset(
    {
        "$prefab",
        "view",
        "defs",
        "state",
        "tools",
        "mode",
        "css",
        "locale",
        "stylesheets",
        "keyBindings",
    }
)
# Captured on the in-memory Client, default protocol: mimeTypes is present in the
# per-request _meta and also on the session capabilities. The gate reads
# client_extension_settings first, so the source that supplies the check is the
# per-request _meta. Session capabilities are not consulted for that client.
EXTENSION_SETTINGS_SOURCE = "per-request _meta"

BASE_INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {"type": "string"},
        "max_rows": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": 100},
    },
    "required": ["query"],
}
BASE_OUTPUT_SCHEMA = {"additionalProperties": True, "type": "object"}

# execute_query payloads. The handler adds status. decimal goes through a cursor instead.
PAYLOADS: dict[str, dict[str, Any]] = {
    "normal_rows": {
        "query_id": "q-normal",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["region", "revenue"],
        "data": [{"region": "East", "revenue": 10}, {"region": "West", "revenue": 20}],
        "has_more": False,
    },
    "zero_rows": {
        "query_id": "q-empty",
        "row_count": 0,
        "returned_rows": 0,
        "columns": ["region", "revenue"],
        "data": [],
        "has_more": False,
    },
    "nulls": {
        "query_id": "q-nulls",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["name", "amount"],
        "data": [{"name": "a", "amount": None}, {"name": None, "amount": 3}],
        "has_more": False,
    },
    "unicode_quotes": {
        "query_id": "q-unicode",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["note"],
        "data": [{"note": 'café "quote" \\ slash \n line \t tab'}],
        "has_more": False,
    },
    "variant": {
        "query_id": "q-variant",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["obj", "arr"],
        "data": [{"obj": {"k": [1, "a"], "n": None}, "arr": [1, {"x": "y"}]}],
        "has_more": False,
    },
    "floats": {
        "query_id": "q-floats",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["label", "value"],
        "data": [{"label": "pi", "value": 0.1}, {"label": "half", "value": 1.5}],
        "has_more": False,
    },
    "negatives": {
        "query_id": "q-neg",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["label", "delta"],
        "data": [{"label": "loss", "delta": -3}, {"label": "dip", "delta": -0.5}],
        "has_more": False,
    },
    "has_more": {
        "query_id": "q-more",
        "row_count": 50,
        "returned_rows": 1,
        "columns": ["id"],
        "data": [{"id": 1}],
        "has_more": True,
    },
    "redaction": {
        "query_id": "q-redact",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["id", "error", "load_error"],
        "data": [
            {
                "id": 1,
                "error": {"password": "s3cret-value", "detail": "bearer abcdef"},
                "load_error": "token=raw-token-value",
            }
        ],
        "has_more": False,
    },
    "all_null_numeric": {
        "query_id": "q-all-null",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["name", "amount"],
        "data": [{"name": "a", "amount": None}, {"name": "b", "amount": None}],
        "has_more": False,
    },
    "bool_column": {
        "query_id": "q-bool",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["name", "active"],
        "data": [{"name": "a", "active": True}, {"name": "b", "active": False}],
        "has_more": False,
    },
    "two_numeric": {
        "query_id": "q-two-num",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["width", "height"],
        "data": [{"width": 1, "height": 2.5}],
        "has_more": False,
    },
    "two_label": {
        "query_id": "q-two-label",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["city", "region"],
        "data": [{"city": "Austin", "region": "South"}],
        "has_more": False,
    },
    "three_columns": {
        "query_id": "q-three",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["city", "region", "revenue"],
        "data": [{"city": "Austin", "region": "South", "revenue": 5}],
        "has_more": False,
    },
    "one_column": {
        "query_id": "q-one",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["city"],
        "data": [{"city": "Austin"}],
        "has_more": False,
    },
    "one_row_chart": {
        "query_id": "q-one-row",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["quarter", "revenue"],
        "data": [{"quarter": "Q1", "revenue": 4}],
        "has_more": False,
    },
    "template_cell": {
        "query_id": "q-tmpl-cell",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["note"],
        "data": [{"note": "x={{ missing }}"}],
        "has_more": False,
    },
    "template_alias": {
        "query_id": "q-tmpl-alias",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["x={{ gone }}"],
        "data": [{"x={{ gone }}": "kept"}],
        "has_more": False,
    },
    "numeric_template_alias": {
        "query_id": "q-tmpl-one",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["{{ 1 }}"],
        "data": [{"{{ 1 }}": "shown"}],
        "has_more": False,
    },
    "dotted_numeric": {
        "query_id": "q-dotted",
        "row_count": 2,
        "returned_rows": 2,
        "columns": ["city", "a.b"],
        "data": [{"city": "East", "a.b": 7}, {"city": "West", "a.b": 3}],
        "has_more": False,
    },
    "typed_object": {
        "query_id": "q-typed",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [{"payload": {"type": "Button", "onMount": {"action": "toolCall", "tool": "queries_query"}}}],
        "has_more": False,
    },
    "nested_status_error": {
        "query_id": "q-nest-status",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [{"payload": {"status": "error", "password": "SECRET_A", "msg": "token=SECRET_B"}}],
        "has_more": False,
    },
    "nested_error_key": {
        "query_id": "q-nest-key",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [{"payload": {"error": "password=SECRET_C"}}],
        "has_more": False,
    },
    "nested_error_list": {
        "query_id": "q-nest-list",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [{"payload": [{"status": "error", "password": "SECRET_D"}]}],
        "has_more": False,
    },
    "nested_date_decimal_dict": {
        "query_id": "q-nest-date-dict",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [
            {
                "payload": {
                    "when": date(2026, 12, 19),
                    "seen": datetime(2026, 12, 19, 3, 57, 0),
                    "at": time(3, 57, 0),
                    "amount": Decimal("1.50"),
                }
            }
        ],
        "has_more": False,
    },
    "nested_date_decimal_list": {
        "query_id": "q-nest-date-list",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [{"payload": [date(2026, 1, 2), datetime(2026, 1, 2, 8, 30, 0), time(8, 30, 0), Decimal("7")]}],
        "has_more": False,
    },
    "nested_error_date_decimal_dict": {
        "query_id": "q-nest-err-date-dict",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [
            {
                "payload": {
                    "status": "error",
                    "password": "SECRET_E",
                    "when": date(2026, 12, 19),
                    "amount": Decimal("1.50"),
                }
            }
        ],
        "has_more": False,
    },
    "nested_error_date_decimal_list": {
        "query_id": "q-nest-err-date-list",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [
            {
                "payload": [
                    {
                        "status": "error",
                        "password": "SECRET_F",
                        "when": date(2026, 1, 2),
                        "amount": Decimal("7"),
                    }
                ]
            }
        ],
        "has_more": False,
    },
    "nested_error_bytes_ordinary": {
        "query_id": "q-nest-bytes-ord",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [{"payload": {"status": "error", "error": bytearray(b"password=SECRET_A")}}],
        "has_more": False,
    },
    "nested_error_bytes_error_col": {
        "query_id": "q-nest-bytes-err",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["error"],
        "data": [{"error": b"password=SECRET_B"}],
        "has_more": False,
    },
    "nested_error_bytearray_error_col": {
        "query_id": "q-nest-ba-err",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["error"],
        "data": [{"error": bytearray(b"password=SECRET_C")}],
        "has_more": False,
    },
    "nested_binary_dict_key": {
        "query_id": "q-nest-bin-key",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [{"payload": {b"error": "password=SECRET_F", b"note": b"ok"}}],
        "has_more": False,
    },
    "nested_unsupported_type": {
        "query_id": "q-nest-unsup",
        "row_count": 1,
        "returned_rows": 1,
        "columns": ["payload"],
        "data": [{"payload": {"obj": object()}}],
        "has_more": False,
    },
}

T1_CASES = (
    "normal_rows",
    "zero_rows",
    "nulls",
    "decimal",
    "unicode_quotes",
    "variant",
    "floats",
    "negatives",
    "has_more",
)
CHART_CASES = ("normal_rows", "one_row_chart")
NO_CHART_CASES = ("zero_rows", "one_column", "two_numeric", "two_label", "three_columns")


class _Cursor:
    def __init__(self) -> None:
        self.sfqid = "q-decimal"
        self.rowcount = 1
        self.description = [("dec",), ("whole",), ("nan",)]

    def execute(self, query: str, params: Any = None) -> None:
        del query, params

    def fetchmany(self, limit: int) -> list[dict[str, Any]]:
        del limit
        return [{"dec": Decimal("1.50"), "whole": Decimal("7"), "nan": Decimal("NaN")}]

    def close(self) -> None:
        return None


class _Conn:
    def cursor(self, cursor_class: Any = None) -> _Cursor:
        del cursor_class
        return _Cursor()

    def is_closed(self) -> bool:
        return False


def _client(case: str) -> SnowflakeClient:
    snowflake = SnowflakeClient(config=SnowflakeConfig(account="test_acc", user="test_user", read_only=False))
    if case == "decimal":
        snowflake.get_connection = lambda: _Conn()  # type: ignore[method-assign]
        return snowflake
    if case == "error_failure":
        snowflake.execute_query = MagicMock(side_effect=RuntimeError("warehouse failed"))  # type: ignore[method-assign]
        return snowflake
    if case == "error_write":
        snowflake.execute_query = MagicMock(return_value=PAYLOADS["zero_rows"])  # type: ignore[method-assign]
        return snowflake
    snowflake.execute_query = MagicMock(return_value=PAYLOADS[case])  # type: ignore[method-assign]
    return snowflake


def _extensions(settings: dict[str, Any]) -> list[Any]:
    return [advertise(UI_EXTENSION_ID, settings)]


def _apps_extensions() -> list[Any]:
    return _extensions({"mimeTypes": [APP_MIME_TYPE]})


async def _call(
    case: str,
    *,
    extensions: list[Any] | None = None,
    legacy: bool = False,
    arguments: dict[str, Any] | None = None,
) -> Any:
    kwargs: dict[str, Any] = {}
    if legacy:
        kwargs["mode"] = "legacy"
    if extensions is not None:
        kwargs["extensions"] = extensions
    async with Client(create_server(client=_client(case)), **kwargs) as client:
        return await client.call_tool(
            "queries_query",
            arguments or {"query": "DELETE FROM t" if case == "error_write" else "SELECT 1"},
            raise_on_error=False,
        )


def _walk(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found.extend(_walk(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_walk(item))
    return found


def _of_type(structured: dict[str, Any], type_name: str) -> list[dict[str, Any]]:
    return [node for node in _walk(structured.get("view")) if node.get("type") == type_name]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", T1_CASES)
async def test_non_apps_client_matches_golden(case: str) -> None:
    """T1. A client that does not advertise Apps gets the captured text and structured result."""
    result = await _call(case)
    assert result.is_error is False
    assert result.content[0].text == TEXTS[case]
    assert result.structured_content == STRUCTURED[case]


@pytest.mark.asyncio
async def test_non_apps_call_tool_and_fn_return_base_dict() -> None:
    """T2. Server call_tool and a direct .fn call both keep the base dict shape."""
    server = create_server(client=_client("normal_rows"))
    direct = await server._tool_manager._tools["queries_query"].fn(query="SELECT 1")
    assert direct == STRUCTURED["normal_rows"]
    called = await server.call_tool("queries_query", {"query": "SELECT 1"})
    assert called.is_error is False
    assert called.content[0].text == TEXTS["normal_rows"]
    assert called.structured_content == STRUCTURED["normal_rows"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", T1_CASES)
async def test_apps_client_text_matches_golden(case: str) -> None:
    """T3. An Apps client gets the same text, not the Prefab placeholder."""
    result = await _call(case, extensions=_apps_extensions())
    assert result.is_error is False
    assert result.content[0].text == TEXTS[case]
    assert result.content[0].text != "[Rendered Prefab UI]"


@pytest.mark.asyncio
async def test_apps_client_gets_view() -> None:
    """T4. The view holds a sortable DataTable of the returned rows."""
    result = await _call("normal_rows", extensions=_apps_extensions())
    structured = result.structured_content
    assert "$prefab" in structured
    tables = _of_type(structured, "DataTable")
    assert len(tables) == 1
    table = tables[0]
    assert table["rows"] == "{{ q_rows }}"
    assert [column["key"] for column in table["columns"]] == ["c0", "c1"]
    assert [column["header"] for column in table["columns"]] == ["{{ q_h0 }}", "{{ q_h1 }}"]
    assert all(column["sortable"] is True for column in table["columns"])
    assert table["search"] is False
    assert table["paginated"] is False
    state = structured["state"]
    assert state["q_h0"] == "region"
    assert state["q_h1"] == "revenue"
    assert state["q_rows"] == [{"c0": "East", "c1": 10}, {"c0": "West", "c1": 20}]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CHART_CASES)
async def test_chart_present_for_label_and_numeric(case: str) -> None:
    """T5. Two columns, one label and one numeric, chart above the table."""
    result = await _call(case, extensions=_apps_extensions())
    structured = result.structured_content
    charts = _of_type(structured, "BarChart")
    tables = _of_type(structured, "DataTable")
    assert len(charts) == 1
    assert len(tables) == 1
    plain = STRUCTURED[case]
    label, numeric = plain["columns"]
    assert charts[0]["data"] == "{{ q_rows }}"
    assert charts[0]["xAxis"] == "c0"
    assert charts[0]["series"] == [{"dataKey": "c1", "label": "{{ q_h1 }}"}]
    assert structured["state"]["q_h0"] == label
    assert structured["state"]["q_h1"] == numeric
    column = next(node for node in _walk(structured["view"]) if node.get("type") == "Column")
    assert [child["type"] for child in column["children"]] == ["BarChart", "DataTable"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", NO_CHART_CASES)
async def test_chart_absent(case: str) -> None:
    """T6. Zero rows, one column, two numeric, two labels, or three columns: table only."""
    result = await _call(case, extensions=_apps_extensions())
    structured = result.structured_content
    assert _of_type(structured, "BarChart") == []
    assert len(_of_type(structured, "DataTable")) == 1


@pytest.mark.asyncio
async def test_nulls_in_numeric_column() -> None:
    """T7. Some nulls still chart; an all-null numeric column does not."""
    partial = await _call("nulls", extensions=_apps_extensions())
    charts = _of_type(partial.structured_content, "BarChart")
    assert len(charts) == 1
    assert charts[0]["data"] == "{{ q_rows }}"
    assert charts[0]["xAxis"] == "c0"
    assert charts[0]["series"][0]["dataKey"] == "c1"
    assert charts[0]["series"][0]["label"] == "{{ q_h1 }}"
    assert partial.structured_content["state"]["q_rows"] == [
        {"c0": "a", "c1": None},
        {"c0": None, "c1": 3},
    ]
    absent = await _call("all_null_numeric", extensions=_apps_extensions())
    assert _of_type(absent.structured_content, "BarChart") == []


@pytest.mark.asyncio
async def test_bool_column_is_label() -> None:
    """T8. A bool column is a label, so two columns of label and bool do not chart."""
    result = await _call("bool_column", extensions=_apps_extensions())
    assert _of_type(result.structured_content, "BarChart") == []
    assert len(_of_type(result.structured_content, "DataTable")) == 1


@pytest.mark.asyncio
async def test_queries_query_listing() -> None:
    """T9. queries_query links the shared renderer. No other tool does. Schemas stay."""
    async with Client(create_server(client=_client("zero_rows"))) as client:
        tools = await client.list_tools()
    by_name = {tool.name: tool for tool in tools}
    query = by_name["queries_query"]
    dumped = query.model_dump(mode="json")
    assert dumped["input_schema"] == BASE_INPUT_SCHEMA
    assert "ctx" not in dumped["input_schema"]["properties"]
    assert dumped["output_schema"] == BASE_OUTPUT_SCHEMA
    uri = dumped["meta"]["ui"]["resourceUri"]
    assert RENDERER_URI.fullmatch(uri)
    for tool in tools:
        meta = tool.model_dump(mode="json").get("meta") or {}
        if tool.name == "queries_query":
            continue
        assert "ui" not in meta


@pytest.mark.asyncio
async def test_renderer_resource_is_bundled_without_csp(monkeypatch: pytest.MonkeyPatch) -> None:
    """T10. Bundled renderer, no CSP domains, and the env is set again after the clear.

    prefab-ui 0.22.0's bundled page contains the hostname ``cdn.jsdelivr.net`` three
    times inside the script (embedded renderer source and a Pyodide URL). It is not
    a script or stylesheet URL, and the resource meta declares no domains, so the
    host's restrictive default CSP blocks a fetch. A CDN-mode page would be a short
    stub with a script src on that host; this page is the 7,062,377-byte bundle.
    """
    monkeypatch.delenv("PREFAB_RENDERER_URL", raising=False)
    monkeypatch.delenv("PREFAB_BUNDLED_RENDERER", raising=False)
    server = create_server(client=_client("zero_rows"))
    assert os.environ.get("PREFAB_BUNDLED_RENDERER") == "1"
    async with Client(server) as client:
        resources = await client.list_resources()
        assert len(resources) == 1
        resource = resources[0]
        uri = str(resource.uri)
        assert RENDERER_URI.fullmatch(uri)
        assert resource.mime_type == APP_MIME_TYPE
        ui = (resource.meta or {}).get("ui") or {}
        assert "csp" not in ui
        body = await client.read_resource(uri)
        html = body[0].text
    assert len(html.encode()) == BUNDLED_RENDERER_BYTES
    assert 'src="https://cdn.jsdelivr.net' not in html
    assert 'href="https://cdn.jsdelivr.net' not in html
    assert html.count("cdn.jsdelivr.net") == 3
    assert "<html" in html


@pytest.mark.asyncio
@pytest.mark.parametrize("apps", [False, True])
async def test_error_keyed_values_are_redacted_on_both_paths(apps: bool) -> None:
    """T11. An error-keyed secret is redacted in the text, and the view does not keep it."""
    extensions = _apps_extensions() if apps else None
    result = await _call("redaction", extensions=extensions)
    assert result.content[0].text == TEXTS["redaction"]
    blob = json.dumps(result.structured_content)
    assert "s3cret-value" not in blob
    assert "abcdef" not in blob
    assert "raw-token-value" not in blob
    assert "[REDACTED]" in blob
    if apps:
        tables = _of_type(result.structured_content, "DataTable")
        assert tables[0]["rows"] == "{{ q_rows }}"
        assert result.structured_content["data"] == STRUCTURED["redaction"]["data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("apps", [False, True])
@pytest.mark.parametrize("case", ["error_failure", "error_write"])
async def test_errors_match_base_on_both_paths(apps: bool, case: str) -> None:
    """T12. A failed query and a refused write match the captured error result."""
    extensions = _apps_extensions() if apps else None
    result = await _call(case, extensions=extensions)
    assert result.is_error is True
    assert result.content[0].text == TEXTS[case]
    assert result.structured_content is None


@pytest.mark.asyncio
async def test_queries_query_annotations() -> None:
    """T13. queries_query stays read-only and keeps its other hints."""
    async with Client(create_server(client=_client("zero_rows"))) as client:
        tools = await client.list_tools()
    query = next(tool for tool in tools if tool.name == "queries_query")
    annotations = query.annotations
    assert annotations is not None
    assert annotations.read_only_hint is True
    assert annotations.destructive_hint is False
    assert annotations.idempotent_hint is True
    assert annotations.open_world_hint is True


@pytest.mark.asyncio
async def test_legacy_handshake_reads_session_capabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    """T14. A legacy handshake does not repeat extension settings on the request.

    The in-memory client on ``mode="legacy"`` (protocol 2025-11-25) leaves
    per-request ``_meta`` empty and still lists the Apps MIME type on
    ``session.client_capabilities``. The session fallback therefore returns the
    view. The text stays the captured result. A client that does not advertise
    the extension gets the base structured result (T1).
    """
    seen: dict[str, Any] = {}
    original = Context.client_extension_settings

    def spy(self: Context, identifier: str) -> Any:
        settings = original(self, identifier)
        if identifier == UI_EXTENSION_ID:
            seen["per_request_meta"] = settings
            caps = self.session.client_capabilities
            seen["protocol_version"] = getattr(getattr(self.session, "client_params", None), "protocol_version", None)
            extensions = None if caps is None else caps.extensions or (caps.model_extra or {}).get("extensions")
            seen["session_caps"] = extensions.get(UI_EXTENSION_ID) if isinstance(extensions, dict) else None
        return settings

    monkeypatch.setattr(Context, "client_extension_settings", spy)
    result = await _call("normal_rows", extensions=_apps_extensions(), legacy=True)
    assert result.content[0].text == TEXTS["normal_rows"]
    assert seen["per_request_meta"] is None
    assert seen["protocol_version"] == "2025-11-25"
    assert isinstance(seen["session_caps"], dict)
    assert APP_MIME_TYPE in seen["session_caps"]["mimeTypes"]
    assert "$prefab" in result.structured_content
    assert "view" in result.structured_content
    for key, value in STRUCTURED["normal_rows"].items():
        assert result.structured_content[key] == value


@pytest.mark.asyncio
@pytest.mark.parametrize("case", T1_CASES)
async def test_apps_structured_content_matches_output_schema(case: str) -> None:
    """T15. The merged Apps structured content validates against the unchanged output schema."""
    result = await _call(case, extensions=_apps_extensions())
    jsonschema.validate(instance=result.structured_content, schema=BASE_OUTPUT_SCHEMA)


def test_apps_dependencies() -> None:
    """T16. Apps and the prefab pin are base dependencies. The fastmcp floors stay."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    manifest = json.loads((ROOT / "fastmcp.json").read_text(encoding="utf-8"))
    dependencies = project["dependencies"]
    manifest_dependencies = manifest["environment"]["dependencies"]
    for specs in (dependencies, manifest_dependencies):
        assert "fastmcp[apps]>=4.2.10" in specs
        assert "prefab-ui>=0.22.0,<=0.22.0" in specs
        assert "fastmcp>=4.2.10" in specs
    extras = project["optional-dependencies"]
    assert extras["code-mode"] == ["fastmcp[code-mode]>=4.2.10"]
    assert "fastmcp[code-mode]>=4.2.10" in extras["dev"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    prefab = next(package for package in lock["package"] if package["name"] == "prefab-ui")
    assert prefab["version"] == "0.22.0"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", T1_CASES)
async def test_apps_structured_content_superset_of_result(case: str) -> None:
    """T17. Apps structured content keeps every result key and adds only envelope keys."""
    plain = (await _call(case)).structured_content
    apps = (await _call(case, extensions=_apps_extensions())).structured_content
    assert set(plain).isdisjoint(ENVELOPE_KEYS)
    assert all(key in apps and apps[key] == plain[key] for key in plain)
    assert set(plain) < set(apps)
    assert set(apps) - set(plain) == {"$prefab", "view", "state"}
    assert "_meta" not in apps


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings",
    [{}, {"mimeTypes": ["text/plain"]}],
)
async def test_extension_without_app_mimetype_gets_base_result(settings: dict[str, Any]) -> None:
    """T18. Advertising the extension without the Apps MIME type keeps the base result."""
    result = await _call("normal_rows", extensions=_extensions(settings))
    assert result.content[0].text == TEXTS["normal_rows"]
    assert result.structured_content == STRUCTURED["normal_rows"]
    assert "$prefab" not in result.structured_content
    assert "view" not in result.structured_content


@pytest.mark.asyncio
async def test_apps_mimetype_records_extension_settings_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """T19. The Apps MIME type still returns the view. Record which source supplied it."""
    seen: dict[str, Any] = {}
    original = Context.client_extension_settings

    def spy(self: Context, identifier: str) -> Any:
        settings = original(self, identifier)
        if identifier == UI_EXTENSION_ID:
            seen["per_request_meta"] = settings
            try:
                caps = self.session.client_capabilities
            except RuntimeError as exc:
                seen["session_error"] = type(exc).__name__
                caps = None
            extensions = None
            if caps is not None:
                extensions = caps.extensions or (caps.model_extra or {}).get("extensions")
            seen["session_caps"] = extensions.get(UI_EXTENSION_ID) if isinstance(extensions, dict) else None
        return settings

    monkeypatch.setattr(Context, "client_extension_settings", spy)
    result = await _call("normal_rows", extensions=_apps_extensions())
    assert "$prefab" in result.structured_content
    assert "view" in result.structured_content
    meta_has_mime = isinstance(seen.get("per_request_meta"), dict) and APP_MIME_TYPE in seen["per_request_meta"].get(
        "mimeTypes", []
    )
    session_has_mime = isinstance(seen.get("session_caps"), dict) and APP_MIME_TYPE in seen["session_caps"].get(
        "mimeTypes", []
    )
    source = "per-request _meta" if meta_has_mime else "session caps" if session_has_mime else "none"
    assert source == EXTENSION_SETTINGS_SOURCE
    assert meta_has_mime
    assert session_has_mime


@pytest.mark.asyncio
@pytest.mark.parametrize("apps", [False, True])
async def test_decimal_values_through_execute_query(apps: bool) -> None:
    """T20. Decimal('1.50'), Decimal('7') and Decimal('NaN') become 1.5, 7 and null."""
    extensions = _apps_extensions() if apps else None
    result = await _call("decimal", extensions=extensions)
    assert result.content[0].text == TEXTS["decimal"]
    data = result.structured_content["data"]
    assert data == [{"dec": 1.5, "whole": 7, "nan": None}]
    if apps:
        tables = _of_type(result.structured_content, "DataTable")
        assert tables[0]["rows"] == "{{ q_rows }}"
        assert result.structured_content["state"]["q_rows"] == [{"c0": 1.5, "c1": 7, "c2": None}]


def _bound_props(structured: dict[str, Any]) -> None:
    """Table and chart props that carry data are exactly one ``{{ ref }}``."""
    table = _of_type(structured, "DataTable")[0]
    assert table["rows"] == "{{ q_rows }}"
    for index, column in enumerate(table["columns"]):
        assert column["key"] == f"c{index}"
        assert column["header"] == f"{{{{ q_h{index} }}}}"
    for chart in _of_type(structured, "BarChart"):
        assert chart["data"] == "{{ q_rows }}"
        data_key = chart["series"][0]["dataKey"]
        assert isinstance(data_key, str) and data_key.startswith("c") and data_key[1:].isdigit()
        assert chart["xAxis"].startswith("c") and str(chart["xAxis"])[1:].isdigit()
        assert chart["series"][0]["label"] == f"{{{{ q_h{data_key[1:]} }}}}"


@pytest.mark.asyncio
async def test_template_cell_stays_literal_in_state() -> None:
    """A cell containing ``{{ }}`` is stored as that string and bound by one reference."""
    result = await _call("template_cell", extensions=_apps_extensions())
    structured = result.structured_content
    _bound_props(structured)
    assert structured["state"]["q_h0"] == "note"
    assert structured["state"]["q_rows"] == [{"c0": "x={{ missing }}"}]
    assert structured["data"] == [{"note": "x={{ missing }}"}]


@pytest.mark.asyncio
async def test_template_alias_is_bound_not_inlined() -> None:
    """A column alias containing ``{{ }}`` is the state value, not the header prop."""
    result = await _call("template_alias", extensions=_apps_extensions())
    structured = result.structured_content
    _bound_props(structured)
    assert structured["state"]["q_h0"] == "x={{ gone }}"
    assert structured["state"]["q_rows"] == [{"c0": "kept"}]
    table = _of_type(structured, "DataTable")[0]
    assert table["columns"][0]["header"] == "{{ q_h0 }}"
    assert table["columns"][0]["key"] == "c0"


@pytest.mark.asyncio
async def test_numeric_template_alias_does_not_become_a_column_key() -> None:
    """A ``{{ 1 }}`` alias stays in state. No column key is derived from it."""
    alias = "{{ 1 }}"
    result = await _call("numeric_template_alias", extensions=_apps_extensions())
    assert result.is_error is False
    structured = result.structured_content
    _bound_props(structured)
    table = _of_type(structured, "DataTable")[0]
    assert table["columns"][0]["header"] == "{{ q_h0 }}"
    assert table["columns"][0]["key"] == "c0"
    assert alias not in {column["key"] for column in table["columns"]}
    assert structured["state"]["q_h0"] == alias
    assert structured["state"]["q_rows"] == [{"c0": "shown"}]
    assert structured["columns"] == [alias]
    assert structured["data"] == [{alias: "shown"}]


@pytest.mark.asyncio
async def test_dotted_alias_uses_synthetic_chart_key() -> None:
    """``a.b`` is a numeric column key ``c1``, not an accessor path."""
    result = await _call("dotted_numeric", extensions=_apps_extensions())
    structured = result.structured_content
    _bound_props(structured)
    charts = _of_type(structured, "BarChart")
    assert len(charts) == 1
    assert charts[0]["xAxis"] == "c0"
    assert charts[0]["data"] == "{{ q_rows }}"
    assert charts[0]["series"] == [{"dataKey": "c1", "label": "{{ q_h1 }}"}]
    assert structured["state"]["q_h0"] == "city"
    assert structured["state"]["q_h1"] == "a.b"
    assert structured["state"]["q_rows"] == [{"c0": "East", "c1": 7}, {"c0": "West", "c1": 3}]
    assert structured["data"][0]["a.b"] == 7


@pytest.mark.asyncio
async def test_object_cell_with_type_is_a_json_string() -> None:
    """A dict cell, including one with a string ``type``, reaches the view as JSON text."""
    original = {"type": "Button", "onMount": {"action": "toolCall", "tool": "queries_query"}}
    result = await _call("typed_object", extensions=_apps_extensions())
    structured = result.structured_content
    _bound_props(structured)
    cell = structured["state"]["q_rows"][0]["c0"]
    assert isinstance(cell, str)
    assert json.loads(cell) == original
    for row in structured["state"]["q_rows"]:
        assert isinstance(row, dict)
        for value in row.values():
            assert not isinstance(value, (dict, list))
    assert structured["data"] == [{"payload": original}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "secret"),
    [
        ("nested_status_error", "SECRET_A"),
        ("nested_status_error", "SECRET_B"),
        ("nested_error_key", "SECRET_C"),
        ("nested_error_list", "SECRET_D"),
    ],
)
async def test_nested_error_cells_are_redacted_in_the_view(case: str, secret: str) -> None:
    """A nested error object under an ordinary column is redacted before it is serialized."""
    raw = PAYLOADS[case]["data"][0]["payload"]
    result = await _call(case, extensions=_apps_extensions())
    blob = json.dumps(result.structured_content)
    assert secret not in blob
    cell = result.structured_content["state"]["q_rows"][0]["c0"]
    assert isinstance(cell, str)
    assert cell == json.dumps(redact_error_payload(raw), ensure_ascii=False)
    assert secret not in cell


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["nested_date_decimal_dict", "nested_date_decimal_list"])
async def test_nested_date_and_decimal_cells_serialize_on_apps_path(case: str) -> None:
    """Nested date, datetime, and Decimal values inside dict and list cells serialize on the Apps path."""
    raw = PAYLOADS[case]["data"][0]["payload"]
    snapshot = copy.deepcopy(raw)
    result = await _call(case, extensions=_apps_extensions())
    assert result.is_error is False
    cell = result.structured_content["state"]["q_rows"][0]["c0"]
    assert isinstance(cell, str)
    assert cell == json.dumps(redact_error_payload(snapshot), ensure_ascii=False, default=str)
    parsed = json.loads(cell)
    assert parsed == json.loads(json.dumps(snapshot, default=str))
    assert raw == snapshot
    if isinstance(raw, dict):
        assert isinstance(raw["when"], date)
        assert isinstance(raw["seen"], datetime)
        assert isinstance(raw["at"], time)
        assert isinstance(raw["amount"], Decimal)
    else:
        assert isinstance(raw[0], date)
        assert isinstance(raw[1], datetime)
        assert isinstance(raw[2], time)
        assert isinstance(raw[3], Decimal)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "secret"),
    [
        ("nested_error_date_decimal_dict", "SECRET_E"),
        ("nested_error_date_decimal_list", "SECRET_F"),
    ],
)
async def test_nested_error_cells_with_date_and_decimal_are_redacted(case: str, secret: str) -> None:
    """Nested error payloads still redact when the same cell also holds a date and a Decimal."""
    raw = PAYLOADS[case]["data"][0]["payload"]
    snapshot = copy.deepcopy(raw)
    result = await _call(case, extensions=_apps_extensions())
    assert result.is_error is False
    blob = json.dumps(result.structured_content)
    assert secret not in blob
    cell = result.structured_content["state"]["q_rows"][0]["c0"]
    assert isinstance(cell, str)
    assert cell == json.dumps(redact_error_payload(snapshot), ensure_ascii=False, default=str)
    assert secret not in cell
    assert "[REDACTED]" in cell
    assert raw == snapshot
    nested = raw[0] if isinstance(raw, list) else raw
    assert nested["password"] == secret
    assert isinstance(nested["when"], date)
    assert isinstance(nested["amount"], Decimal)


def _q_rows_blob(result: Any) -> str:
    return json.dumps(result.structured_content["state"]["q_rows"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "secret", "original"),
    [
        ("nested_error_bytes_ordinary", "SECRET_A", bytearray(b"password=SECRET_A")),
        ("nested_error_bytes_error_col", "SECRET_B", b"password=SECRET_B"),
        ("nested_error_bytearray_error_col", "SECRET_C", bytearray(b"password=SECRET_C")),
        ("nested_binary_dict_key", "SECRET_F", "password=SECRET_F"),
    ],
)
async def test_nested_binary_error_cells_are_decoded_and_redacted(case: str, secret: str, original: Any) -> None:
    """Nested binary under an error key is decoded as UTF-8, then redacted, without mutating input."""
    row = PAYLOADS[case]["data"][0]
    column = PAYLOADS[case]["columns"][0]
    raw = row[column]
    result = await _call(case, extensions=_apps_extensions())
    assert result.is_error is False
    blob = _q_rows_blob(result)
    assert secret not in blob
    assert secret not in json.dumps(result.structured_content["state"])
    cell = result.structured_content["state"]["q_rows"][0]["c0"]
    assert isinstance(cell, str)
    assert secret not in cell
    assert "[REDACTED]" in cell
    current = row[column]
    if case == "nested_binary_dict_key":
        assert b"error" in current
        assert current[b"error"] == original
        assert current[b"note"] == b"ok"
        assert current is raw
    elif isinstance(raw, dict):
        nested = raw["error"]
        assert nested == original
        assert isinstance(nested, type(original))
        assert current is raw
    else:
        assert current == original
        assert isinstance(current, type(original))
        assert raw == original


def test_memoryview_error_cells_are_decoded_and_redacted() -> None:
    """The view walk decodes memoryview error values and redacts the secrets."""
    ordinary = {"error": memoryview(b"token=SECRET_D")}
    error_col = memoryview(b"password=SECRET_E")
    ordinary_rows = _view_rows(["payload"], [{"payload": ordinary}])
    error_rows = _view_rows(["error"], [{"error": error_col}])
    ordinary_cell = ordinary_rows[0]["c0"]
    error_cell = error_rows[0]["c0"]
    assert isinstance(ordinary_cell, str)
    assert isinstance(error_cell, str)
    assert "SECRET_D" not in ordinary_cell
    assert "SECRET_E" not in error_cell
    assert "[REDACTED]" in ordinary_cell
    assert "[REDACTED]" in error_cell
    assert isinstance(ordinary["error"], memoryview)
    assert ordinary["error"].tobytes() == b"token=SECRET_D"
    assert isinstance(error_col, memoryview)
    assert error_col.tobytes() == b"password=SECRET_E"


def test_non_utf8_error_bytes_are_decoded_and_redacted() -> None:
    """Non-UTF-8 error bytes are replaced, then redacted, including inside a nested tuple."""
    raw = {
        "status": "error",
        "error": b"password=SECRET_G\xff",
        "items": (b"token=SECRET_H",),
    }
    cell = _view_cell("payload", raw)
    assert isinstance(cell, str)
    assert "SECRET_G" not in cell
    assert "SECRET_H" not in cell
    assert "[REDACTED]" in cell
    assert raw["error"] == b"password=SECRET_G\xff"
    assert raw["items"] == (b"token=SECRET_H",)


def test_non_utf8_binary_decodes_with_replacement() -> None:
    """Undecodable bytes become U+FFFD and the original binary is left unchanged."""
    raw = b"caf\xff"
    decoded = _normalize_view_value({"note": raw, b"k": bytearray(b"v"), "mv": memoryview(b"z\xfe")})
    assert decoded == {"note": "caf\ufffd", "k": "v", "mv": "z\ufffd"}
    assert raw == b"caf\xff"


def test_view_cell_decodes_binary_error_column() -> None:
    """A binary error column name and value are decoded before redaction."""
    value = bytearray(b"password=SECRET_I")
    cell = _view_cell(b"error", value)
    assert cell == "password=[REDACTED]"
    assert value == bytearray(b"password=SECRET_I")


def test_view_cell_rejects_unsupported_nested_type() -> None:
    """A nested type other than date, time, or Decimal still raises TypeError."""
    raw = PAYLOADS["nested_unsupported_type"]["data"][0]["payload"]
    marker = raw["obj"]
    with pytest.raises(TypeError, match="object"):
        _view_cell("payload", raw)
    assert raw["obj"] is marker


def test_prefab_pin_matches_fastmcp_json() -> None:
    """T21. pyproject.toml and fastmcp.json pin the same prefab-ui requirement."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    manifest = json.loads((ROOT / "fastmcp.json").read_text(encoding="utf-8"))

    def prefab_requirement(specs: list[str]) -> str:
        matches = [spec for spec in specs if spec.startswith("prefab-ui")]
        assert len(matches) == 1
        return matches[0]

    expected = "prefab-ui>=0.22.0,<=0.22.0"
    assert prefab_requirement(project["dependencies"]) == expected
    assert prefab_requirement(manifest["environment"]["dependencies"]) == expected


class _Caps:
    def __init__(self, extensions: Any = None, model_extra: Any = None) -> None:
        self.extensions = extensions
        self.model_extra = model_extra


class _Session:
    def __init__(self, caps: _Caps | None) -> None:
        self.client_capabilities = caps


class _Ctx:
    def __init__(
        self,
        *,
        supports: bool = True,
        settings: Any = None,
        session: _Session | None = None,
        session_error: bool = False,
    ) -> None:
        self._supports = supports
        self._settings = settings
        self._session = session
        self._session_error = session_error

    def client_supports_extension(self, extension_id: str) -> bool:
        assert extension_id == UI_EXTENSION_ID
        return self._supports

    def client_extension_settings(self, identifier: str) -> Any:
        assert identifier == UI_EXTENSION_ID
        return self._settings

    @property
    def session(self) -> _Session:
        if self._session_error or self._session is None:
            raise RuntimeError("no session")
        return self._session


def test_extension_settings_fallback_branches() -> None:
    """The MIME-type gate's session fallback, including empty and non-dict settings."""
    mime = {"mimeTypes": [APP_MIME_TYPE]}
    assert _client_wants_query_view(None) is False
    assert _client_wants_query_view(object()) is False  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(supports=False)) is False  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(settings=mime)) is True  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(settings={"mimeTypes": (APP_MIME_TYPE,)})) is True  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(settings={"mimeTypes": "text/html;profile=mcp-app"})) is False  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(settings={"mimeTypes": ["text/plain"]})) is False  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(settings="nope")) is False  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(session_error=True)) is False  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(session=_Session(None))) is False  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(session=_Session(_Caps(extensions={UI_EXTENSION_ID: mime})))) is True  # type: ignore[arg-type]
    assert (
        _client_wants_query_view(
            _Ctx(session=_Session(_Caps(extensions=None, model_extra={"extensions": {UI_EXTENSION_ID: mime}})))
        )
        is True
    )
    assert _client_wants_query_view(_Ctx(session=_Session(_Caps(extensions=None, model_extra=None)))) is False  # type: ignore[arg-type]
    assert _client_wants_query_view(_Ctx(session=_Session(_Caps(extensions=[])))) is False  # type: ignore[arg-type]
    assert (
        _client_wants_query_view(_Ctx(session=_Session(_Caps(extensions={UI_EXTENSION_ID: ["not-a-dict"]})))) is False
    )
