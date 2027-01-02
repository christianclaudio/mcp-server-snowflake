"""Cortex search, agent, and REST tools that extend the SQL function catalog."""

from __future__ import annotations

import json
import re
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from snowflake_mcp.connection import (
    QUOTED_NAME_NOTE,
    Identifier,
    OptionalIdentifier,
    SnowflakeClient,
    enforce_caller_read_only_sql,
    qualify_ident,
    quote_ident,
    quote_literal,
    show_sql,
    with_quoted_names,
)
from snowflake_mcp.errors import status_error
from snowflake_mcp.rest import quote_path, rest_for
from snowflake_mcp.tools.gap_common import (
    as_int,
    as_object,
    as_str_list,
    deny_write,
    require_confirm,
    run_sql,
    touch_idents,
)

_TARGET_LAG = re.compile(r"^[1-9][0-9]* (second|minute|hour|day)s?$", re.IGNORECASE)
# A committed version is ``VERSION$N`` (for example ``!VERSION$2``).
# https://docs.snowflake.com/en/sql-reference/functions/data_agent_run-snowflake-cortex
_AGENT_VERSION = re.compile(r"^(?:[A-Za-z0-9_.-]+|VERSION\$[0-9]+)$")
# The Messages endpoint lists ``anthropic-version: 2023-06-01`` as a required header.
_MESSAGES_HEADERS = {"anthropic-version": "2023-06-01"}
_SEARCH_DOCS = "https://docs.snowflake.com/en/sql-reference/sql/create-cortex-search"
_REST_DOCS = "https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-rest-api"
_ANALYST_SPEC = "https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/rest-api"
_VERIFIED_QUERY_DOCS = "https://docs.snowflake.com/en/user-guide/views-semantic/verified-query-suggestions"
_ANALYST_OPTIMIZATION_DOCS = (
    "https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/analyst-optimization"
)
_UNDOCUMENTED_BODY = "Snowflake does not publicly document the request body."
_VERIFIED_QUERY_REQUEST = f"{_UNDOCUMENTED_BODY} Related page (it does not define this body): {_VERIFIED_QUERY_DOCS}"
_OPTIMIZATION_REQUEST = (
    f"{_UNDOCUMENTED_BODY} Related page (it does not define this body): {_ANALYST_OPTIMIZATION_DOCS}"
)


def _columns(names: list[str]) -> str:
    return ", ".join(quote_ident(name) for name in names)


def _agent_payload(row: object) -> dict[str, Any] | None:
    """Top-level DATA_AGENT_RUN object from one result row, or None when the row is not that shape."""
    if not isinstance(row, dict):
        return None
    raw = row["RESPONSE"] if "RESPONSE" in row else row.get("response")
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return decoded if isinstance(decoded, dict) else None


def _agent_error_code(value: object) -> str | None:
    """Non-empty string or non-bool integer ``error_code``, else None."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    if isinstance(value, str) and not value:
        return None
    return str(value)


def _raise_agent_run_error(data: object) -> None:
    """Raise when a DATA_AGENT_RUN row's top-level object carries ``error_code`` and ``message``.

    Nested message errors, warnings, and in-progress responses are left unchanged.
    https://docs.snowflake.com/en/sql-reference/functions/data_agent_run-snowflake-cortex
    """
    if not isinstance(data, list):
        return
    for row in data:
        payload = _agent_payload(row)
        if payload is None:
            continue
        code = _agent_error_code(payload.get("error_code"))
        message = payload.get("message")
        if code is None or not isinstance(message, str):
            continue
        details: dict[str, Any] = {}
        if "request_id" in payload and payload["request_id"] is not None:
            details["request_id"] = payload["request_id"]
        raise status_error(f"{code}: {message}", **details)


def _sse_events(text: str) -> list[tuple[str, str]]:
    """Split an SSE stream into ``(event, data)`` pairs.

    Lines split on CRLF, CR, and LF. A blank line or EOF dispatches the current event.
    Comment lines are ignored. Multiple ``data:`` lines join with a newline after one optional
    leading space.
    """
    events: list[tuple[str, str]] = []
    event_name = ""
    data_lines: list[str] = []
    saw_field = False

    def dispatch() -> None:
        nonlocal event_name, data_lines, saw_field
        if saw_field:
            events.append((event_name, "\n".join(data_lines)))
        event_name = ""
        data_lines = []
        saw_field = False

    for line in re.split(r"\r\n|\n|\r", text):
        if line == "":
            dispatch()
            continue
        if line.startswith(":"):
            continue
        if ":" in line:
            field, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
        else:
            field, value = line, ""
        if field == "event":
            event_name = value
            saw_field = True
        elif field == "data":
            data_lines.append(value)
            saw_field = True
    dispatch()
    return events


def _error_entry(code: object, message: object) -> str:
    """One ``code: message`` fragment for a collected SSE error."""
    code_text = "" if code is None else str(code)
    message_text = "" if message is None else str(message)
    if code_text and message_text:
        return f"{code_text}: {message_text}"
    return code_text or message_text or "error"


def _raise_semantic_model_sse_error(result: object) -> None:
    """Raise when a fast-generation SSE body reports ``event: error`` or ``json_proto.errors``.

    Dict, ``None``, and successful streams are left unchanged. Only this tool parses SSE.
    """
    if not isinstance(result, str):
        return
    collected: list[str] = []
    request_id: object | None = None
    for event_name, data in _sse_events(result):
        if event_name == "done" or data == "done":
            continue
        payload: Any = None
        parsed = False
        if data:
            try:
                payload = json.loads(data)
                parsed = True
            except json.JSONDecodeError:
                parsed = False
        if event_name == "error":
            if parsed and isinstance(payload, dict):
                collected.append(_error_entry(payload.get("code"), payload.get("message")))
                if request_id is None and payload.get("request_id") is not None:
                    request_id = payload.get("request_id")
            else:
                collected.append(data or "error")
        if not parsed or not isinstance(payload, dict):
            continue
        proto = payload.get("json_proto")
        if not isinstance(proto, dict):
            continue
        errors = proto.get("errors")
        if isinstance(errors, list) and errors:
            for item in errors:
                if isinstance(item, dict):
                    collected.append(_error_entry(item.get("code"), item.get("message")))
                else:
                    collected.append(str(item))
            extensions = proto.get("extensions")
            if request_id is None and isinstance(extensions, dict) and extensions.get("request_id") is not None:
                request_id = extensions.get("request_id")
    if not collected:
        return
    details: dict[str, Any] = {}
    if request_id is not None:
        details["request_id"] = request_id
    raise status_error("; ".join(collected), **details)


def _rest(client: SnowflakeClient, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    try:
        return rest_for(client).request(method, path, **kwargs)
    except Exception as exc:
        failure = status_error(exc)
    raise failure from None


def register_cortex_gap_tools(mcp: FastMCP, client: SnowflakeClient) -> None:
    """Register Cortex agent, search-service, and REST tools."""

    @mcp.tool(
        name="run_agent",
        description=(
            "Run a Cortex Agent with SNOWFLAKE.CORTEX.DATA_AGENT_RUN. Agent tools may write. "
            "https://docs.snowflake.com/en/sql-reference/functions/data_agent_run-snowflake-cortex"
        ),
    )
    async def snowflake_run_agent(
        agent_name: Identifier,
        request: dict[str, Any],
        version: str | None = None,
        create_thread_if_not_present: bool | None = None,
        database: OptionalIdentifier = None,
        schema_name: OptionalIdentifier = None,
    ) -> dict[str, Any]:
        """Call ``SNOWFLAKE.CORTEX.DATA_AGENT_RUN``.

        The first argument is the qualified agent name, with an optional ``!<version>``.
        The second is the request body as a JSON string. The optional third argument
        creates a thread when the caller set ``create_thread_if_not_present``.

        https://docs.snowflake.com/en/sql-reference/functions/data_agent_run-snowflake-cortex
        """
        deny_write(client)
        body = as_object(request, "request")
        if version is not None and not _AGENT_VERSION.fullmatch(version):
            raise status_error("version may contain only letters, digits, '_', '.' and '-', or be VERSION$<n>.")
        if create_thread_if_not_present is not None and not isinstance(create_thread_if_not_present, bool):
            raise status_error("create_thread_if_not_present must be a boolean.")
        try:
            qualified = qualify_ident(
                agent_name, database or client.config.database, schema_name or client.config.schema_name
            )
            agent_ref = qualified if version is None else f"{qualified}!{version}"
            args = f"{quote_literal(agent_ref)}, {quote_literal(json.dumps(body, separators=(',', ':')))}"
            if create_thread_if_not_present is not None:
                args += ", TRUE" if create_thread_if_not_present else ", FALSE"
            sql = f"SELECT SNOWFLAKE.CORTEX.DATA_AGENT_RUN({args}) AS response"
            res = run_sql(client, sql)
            _raise_agent_run_error(res.get("data"))
            return {"status": "success", "agent": agent_ref, "result": res.get("data")}
        except Exception as exc:
            failure = status_error(exc)
        raise failure from None

    @mcp.tool(
        name="list_agents",
        description=f"List Cortex agents. https://docs.snowflake.com/en/sql-reference/sql/show-agents {QUOTED_NAME_NOTE}",
    )
    async def snowflake_list_agents(
        database: OptionalIdentifier = None,
        schema_name: OptionalIdentifier = None,
        pattern: str | None = None,
    ) -> dict[str, Any]:
        """``SHOW AGENTS`` with ``LIKE`` before ``IN``.

        https://docs.snowflake.com/en/sql-reference/sql/show-agents
        """
        try:
            sql = show_sql(
                "AGENTS",
                pattern=pattern,
                database=database or client.config.database,
                schema=schema_name or client.config.schema_name,
            )
            res = run_sql(client, sql)
            return {"status": "success", "agents": with_quoted_names(res.get("data", []))}
        except Exception as exc:
            failure = status_error(exc)
        raise failure from None

    @mcp.tool(
        name="list_search_services",
        description=(
            "List Cortex Search services. "
            "https://docs.snowflake.com/en/sql-reference/sql/show-cortex-search " + QUOTED_NAME_NOTE
        ),
    )
    async def snowflake_list_search_services(pattern: str | None = None) -> dict[str, Any]:
        """``SHOW CORTEX SEARCH SERVICES [ LIKE PATTERN '<pattern>' ]``.

        The documented grammar uses ``LIKE PATTERN``, not ``LIKE``, and has no ``IN`` clause.
        https://docs.snowflake.com/en/sql-reference/sql/show-cortex-search
        """
        try:
            sql = "SHOW CORTEX SEARCH SERVICES"
            if pattern:
                sql += f" LIKE PATTERN {quote_literal(pattern)}"
            res = run_sql(client, sql)
            return {"status": "success", "services": with_quoted_names(res.get("data", []))}
        except Exception as exc:
            failure = status_error(exc)
        raise failure from None

    @mcp.tool(
        name="describe_search_service",
        description="Describe a Cortex Search service. https://docs.snowflake.com/en/sql-reference/sql/desc-cortex-search",
    )
    async def snowflake_describe_search_service(
        service_name: Identifier,
        database: OptionalIdentifier = None,
        schema_name: OptionalIdentifier = None,
    ) -> dict[str, Any]:
        """``DESCRIBE CORTEX SEARCH SERVICE``.

        https://docs.snowflake.com/en/sql-reference/sql/desc-cortex-search
        """
        try:
            target = qualify_ident(
                service_name, database or client.config.database, schema_name or client.config.schema_name
            )
            res = run_sql(client, f"DESCRIBE CORTEX SEARCH SERVICE {target}")
            return {"status": "success", "service": target, "details": res.get("data", [])}
        except Exception as exc:
            failure = status_error(exc)
        raise failure from None

    @mcp.tool(
        name="create_search_service",
        description=("Create a Cortex Search service. The AS query must be read-only SQL. " + _SEARCH_DOCS),
    )
    async def snowflake_create_search_service(
        service_name: Identifier,
        search_column: Identifier,
        attributes: list[str],
        warehouse: Identifier,
        target_lag: str,
        query: str,
        database: OptionalIdentifier = None,
        schema_name: OptionalIdentifier = None,
        if_not_exists: bool = True,
    ) -> dict[str, Any]:
        """``CREATE CORTEX SEARCH SERVICE ... ON ... ATTRIBUTES ... WAREHOUSE ... TARGET_LAG ... AS``.

        The caller query is refused unless it is read-only SQL, in every mode.
        https://docs.snowflake.com/en/sql-reference/sql/create-cortex-search
        """
        deny_write(client)
        touch_idents(service_name, search_column, warehouse, database, schema_name)
        columns = as_str_list(attributes, "attributes")
        if not columns:
            raise status_error("attributes must name at least one column.")
        if not _TARGET_LAG.fullmatch(target_lag.strip()):
            raise status_error("target_lag must look like '1 hour' (seconds, minutes, hours, or days).")
        enforce_caller_read_only_sql(query, tool="cortex_create_search_service")
        try:
            target = qualify_ident(
                service_name, database or client.config.database, schema_name or client.config.schema_name
            )
            exists = "IF NOT EXISTS " if if_not_exists else ""
            sql = (
                f"CREATE CORTEX SEARCH SERVICE {exists}{target} "
                f"ON {quote_ident(search_column)} "
                f"ATTRIBUTES {_columns(columns)} "
                f"WAREHOUSE = {quote_ident(warehouse)} "
                f"TARGET_LAG = {quote_literal(target_lag.strip())} "
                f"AS {query}"
            )
            res = run_sql(client, sql)
            return {"status": "success", "service": target, "result": res.get("data")}
        except Exception as exc:
            failure = status_error(exc)
        raise failure from None

    @mcp.tool(
        name="suspend_search_service",
        description=(
            "Suspend a Cortex Search service. Requires confirmation. "
            "https://docs.snowflake.com/en/sql-reference/sql/alter-cortex-search"
        ),
    )
    async def snowflake_suspend_search_service(
        service_name: Identifier,
        target: str | None = None,
        confirm: bool = False,
        database: OptionalIdentifier = None,
        schema_name: OptionalIdentifier = None,
    ) -> dict[str, Any]:
        """``ALTER CORTEX SEARCH SERVICE <name> SUSPEND [ INDEXING | SERVING ]``.

        https://docs.snowflake.com/en/sql-reference/sql/alter-cortex-search
        """
        return await _alter_search(client, service_name, "SUSPEND", target, database, schema_name, confirm)

    @mcp.tool(
        name="resume_search_service",
        description=(
            "Resume a Cortex Search service. Requires confirmation. "
            "https://docs.snowflake.com/en/sql-reference/sql/alter-cortex-search"
        ),
    )
    async def snowflake_resume_search_service(
        service_name: Identifier,
        target: str | None = None,
        confirm: bool = False,
        database: OptionalIdentifier = None,
        schema_name: OptionalIdentifier = None,
    ) -> dict[str, Any]:
        """``ALTER CORTEX SEARCH SERVICE <name> RESUME [ INDEXING | SERVING ]``.

        https://docs.snowflake.com/en/sql-reference/sql/alter-cortex-search
        """
        return await _alter_search(client, service_name, "RESUME", target, database, schema_name, confirm)

    @mcp.tool(
        name="drop_search_service",
        description="Drop a Cortex Search service. Requires confirmation. https://docs.snowflake.com/en/sql-reference/sql/drop-cortex-search",
    )
    async def snowflake_drop_search_service(
        service_name: Identifier,
        confirm: bool = False,
        database: OptionalIdentifier = None,
        schema_name: OptionalIdentifier = None,
    ) -> dict[str, Any]:
        """``DROP CORTEX SEARCH SERVICE <name>``.

        The documented syntax has no ``IF EXISTS`` clause.
        https://docs.snowflake.com/en/sql-reference/sql/drop-cortex-search
        """
        deny_write(client)
        require_confirm(confirm, f"Destructive: To drop Cortex Search service '{service_name}', set confirm=True.")
        try:
            target = qualify_ident(
                service_name, database or client.config.database, schema_name or client.config.schema_name
            )
            res = run_sql(client, f"DROP CORTEX SEARCH SERVICE {target}")
            return {"status": "success", "service": target, "result": res.get("data")}
        except Exception as exc:
            failure = status_error(exc)
        raise failure from None

    @mcp.tool(
        name="suggest_search",
        description=(
            "Suggest Cortex Search completions. Read-only. "
            "https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-search/cortex-search-rest-api"
        ),
    )
    async def snowflake_suggest_search(
        service_name: str,
        query: str,
        database: str | None = None,
        schema_name: str | None = None,
        columns: list[str] | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """``POST .../cortex-search-services/{service_name}:suggest``.

        The body is ``query`` (required), optional ``columns``, and optional ``limit``,
        as the Cortex Search service specification defines them.
        """
        db = database or client.config.database
        sch = schema_name or client.config.schema_name
        if not db or not sch:
            raise status_error("database and schema_name are required.")
        body: dict[str, Any] = {"query": query}
        if columns is not None:
            body["columns"] = as_str_list(columns, "columns")
        if limit is not None:
            body["limit"] = as_int(limit, "limit")
        path = (
            f"/api/v2/databases/{quote_path(db)}/schemas/{quote_path(sch)}"
            f"/cortex-search-services/{quote_path(service_name)}:suggest"
        )
        result = _rest(client, "POST", path, json_body=body)
        return {"status": "success", "suggestions": result.get("data")}

    @mcp.tool(
        name="list_models",
        description=f"List Cortex inference models. {_REST_DOCS}",
    )
    async def snowflake_list_models() -> dict[str, Any]:
        """``GET /api/v2/cortex/models``.

        https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-rest-api
        """
        # Snowflake answers this GET with 415 when it has no Content-Type and 400 when it has no body;
        # it lists the models only for a JSON body, so send {} (httpx adds the JSON Content-Type).
        result = _rest(client, "GET", "/api/v2/cortex/models", json_body={})
        return {"status": "success", "models": result.get("data")}

    @mcp.tool(
        name="chat_completion",
        description=(
            "Cortex chat completions (OpenAI-compatible). This call is a write: it is open-world "
            f"and is refused in read-only mode. {_REST_DOCS}"
        ),
    )
    async def snowflake_chat_completion(request: dict[str, Any]) -> dict[str, Any]:
        """``POST /api/v2/cortex/v1/chat/completions``.

        ``request`` is the JSON body documented for the OpenAI-compatible endpoint.
        https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-rest-api
        """
        deny_write(client)
        body = as_object(request, "request")
        result = _rest(client, "POST", "/api/v2/cortex/v1/chat/completions", json_body=body)
        return {"status": "success", "completion": result.get("data")}

    @mcp.tool(
        name="message_completion",
        description=(
            f"Cortex Anthropic-compatible messages. This call is a write and is refused in read-only mode. {_REST_DOCS}"
        ),
    )
    async def snowflake_message_completion(request: dict[str, Any]) -> dict[str, Any]:
        """``POST /api/v2/cortex/v1/messages``.

        Sends the ``anthropic-version: 2023-06-01`` header the endpoint requires.
        https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-rest-api
        """
        deny_write(client)
        body = as_object(request, "request")
        result = _rest(
            client, "POST", "/api/v2/cortex/v1/messages", json_body=body, extra_headers=dict(_MESSAGES_HEADERS)
        )
        return {"status": "success", "message": result.get("data")}

    @mcp.tool(
        name="generate_response",
        description=(
            "Preview: Cortex Responses API (OpenAI models on AWS only). This call is a write and is "
            f"refused in read-only mode. {_REST_DOCS}"
        ),
    )
    async def snowflake_generate_response(request: dict[str, Any]) -> dict[str, Any]:
        """``POST /api/v2/cortex/v1/responses``.

        Preview. The endpoint is documented on the Cortex REST API page and is not in the
        pinned REST specification snapshot.
        https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-rest-api
        """
        deny_write(client)
        body = as_object(request, "request")
        result = _rest(client, "POST", "/api/v2/cortex/v1/responses", json_body=body)
        return {"status": "success", "response": result.get("data")}

    @mcp.tool(
        name="suggest_verified_queries",
        description=(
            "Suggest verified queries for a semantic model. Read-only. "
            f"{_UNDOCUMENTED_BODY} Related page (it does not define this body): {_VERIFIED_QUERY_DOCS}"
        ),
    )
    async def snowflake_suggest_verified_queries(
        request: Annotated[dict[str, Any], Field(description=_VERIFIED_QUERY_REQUEST)],
    ) -> dict[str, Any]:
        """``POST /api/v2/cortex/analyst/verified-query-suggestions``.

        Snowflake does not publicly document the request body. The related page is
        verified-query suggestions; that page does not define this body.
        """
        return await _analyst(client, "/api/v2/cortex/analyst/verified-query-suggestions", request)

    @mcp.tool(
        name="generate_semantic_model",
        description=f"Generate a semantic model (fast generation). Read-only. {_ANALYST_SPEC}",
    )
    async def snowflake_generate_semantic_model(request: dict[str, Any]) -> dict[str, Any]:
        """``POST /api/v2/cortex/analyst/fast-generation``."""
        result = await _analyst(client, "/api/v2/cortex/analyst/fast-generation", request)
        _raise_semantic_model_sse_error(result.get("result"))
        return result

    @mcp.tool(
        name="preselect_semantic_model_tables",
        description=f"Pre-select tables for a semantic model. Read-only. {_ANALYST_SPEC}",
    )
    async def snowflake_preselect_semantic_model_tables(request: dict[str, Any]) -> dict[str, Any]:
        """``POST /api/v2/cortex/analyst/pre-selection``."""
        return await _analyst(client, "/api/v2/cortex/analyst/pre-selection", request)

    @mcp.tool(
        name="suggest_semantic_model_metrics",
        description=(
            "Suggest filters and metrics for a semantic model. Read-only. "
            f"{_UNDOCUMENTED_BODY} Related page (it does not define this body): {_VERIFIED_QUERY_DOCS}"
        ),
    )
    async def snowflake_suggest_semantic_model_metrics(
        request: Annotated[dict[str, Any], Field(description=_VERIFIED_QUERY_REQUEST)],
    ) -> dict[str, Any]:
        """``POST /api/v2/cortex/analyst/filters-and-metrics-suggestions``.

        Snowflake does not publicly document the request body. The related page is
        verified-query suggestions; that page does not define this body.
        """
        return await _analyst(client, "/api/v2/cortex/analyst/filters-and-metrics-suggestions", request)

    @mcp.tool(
        name="list_semantic_model_optimizations",
        description=(
            "List agentic semantic-model optimizations. Read-only. "
            f"{_UNDOCUMENTED_BODY} Related page (it does not define this body): {_ANALYST_OPTIMIZATION_DOCS}"
        ),
    )
    async def snowflake_list_semantic_model_optimizations(
        request: Annotated[dict[str, Any], Field(description=_OPTIMIZATION_REQUEST)],
    ) -> dict[str, Any]:
        """``POST /api/v2/cortex/analyst/agentic-optimizations`` (a list, per the specification).

        Snowflake does not publicly document the request body. The related page is
        analyst optimization; that page does not define this body.
        """
        return await _analyst(client, "/api/v2/cortex/analyst/agentic-optimizations", request, "optimizations")

    @mcp.tool(
        name="get_semantic_model_optimization",
        description=f"Get one agentic semantic-model optimization. Read-only. {_ANALYST_SPEC}",
    )
    async def snowflake_get_semantic_model_optimization(optimization_name: str) -> dict[str, Any]:
        """``GET /api/v2/cortex/analyst/agentic-optimization?optimization_name=``.

        ``optimization_name`` is the required query parameter in the specification.
        """
        result = _rest(
            client,
            "GET",
            "/api/v2/cortex/analyst/agentic-optimization",
            query={"optimization_name": optimization_name},
        )
        return {"status": "success", "optimization": result.get("data")}


async def _alter_search(
    client: SnowflakeClient,
    service_name: str,
    action: str,
    target: str | None,
    database: str | None,
    schema_name: str | None,
    confirm: bool,
) -> dict[str, Any]:
    deny_write(client)
    require_confirm(confirm, f"To {action.lower()} Cortex Search service '{service_name}', set confirm=True.")
    touch_idents(service_name, database, schema_name)
    scope = None
    if target is not None:
        scope = target.strip().upper()
        if scope not in {"INDEXING", "SERVING"}:
            raise status_error("target must be INDEXING or SERVING.")
    try:
        name = qualify_ident(service_name, database or client.config.database, schema_name or client.config.schema_name)
        sql = f"ALTER CORTEX SEARCH SERVICE {name} {action}"
        if scope:
            sql += f" {scope}"
        res = run_sql(client, sql)
        return {"status": "success", "service": name, "result": res.get("data")}
    except Exception as exc:
        failure = status_error(exc)
    raise failure from None


async def _analyst(client: SnowflakeClient, path: str, request: object, key: str = "result") -> dict[str, Any]:
    body = as_object(request, "request")
    result = _rest(client, "POST", path, json_body=body)
    return {"status": "success", key: result.get("data")}
