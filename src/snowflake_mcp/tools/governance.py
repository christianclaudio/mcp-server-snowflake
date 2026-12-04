"""User, role, privilege, and access control governance tools."""

from __future__ import annotations

import logging
from typing import Any

from fastmcp import Context, FastMCP
from mcp.types import ToolListChangedNotification
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import (
    EXACT_NAME_NOTE,
    QUOTED_NAME_NOTE,
    Identifier,
    OptionalIdentifier,
    SnowflakeClient,
    drop_result,
    exact_show_rows,
    ident_error,
    quote_ident,
    quote_literal,
    read_only_enabled,
    show_like_name,
    show_not_found,
    with_quoted_names,
)
from snowflake_mcp.errors import SafetyViolationError, status_error
from snowflake_mcp.tools.governance_gap import register_governance_gap_tools

logger = logging.getLogger("snowflake_mcp")


def _tool_list_state(config: SnowflakeConfig) -> tuple[str | None, bool]:
    """What a client can see of a connection: its profile name and its read-only state.

    ``tools/list`` depends on the read-only state alone (``ReadOnlyToolFilter``), so a switch
    between two writable profiles leaves the list as it was. The profile name stays in the
    state so that any change of active profile is announced.
    """
    return config.connection_name, read_only_enabled(config)


async def _notify_tools_changed(mcp: FastMCP, ctx: Context) -> None:
    """Tell clients the tool list changed; a failure to notify is logged and never raised.

    Two paths, one per protocol era. ``FastMCP.notify_tools_changed`` publishes server-wide to
    every open ``subscriptions/listen`` stream that asked for tool changes (2026-07-28, which
    has no other channel). A handshake-era session has no such stream, so the calling session
    gets ``notifications/tools/list_changed`` from this request; other handshake-era sessions
    see the change on their next ``tools/list``.
    """
    try:
        await mcp.notify_tools_changed()
        request_context = ctx.request_context
        if request_context is not None and request_context.protocol_version not in MODERN_PROTOCOL_VERSIONS:
            await ctx.send_notification(ToolListChangedNotification())
    except Exception:
        logger.warning("Could not send the tools list_changed notification.")



def register_governance_tools(mcp: FastMCP, client: SnowflakeClient) -> None:
    """Register governance and RBAC tools."""
    register_governance_gap_tools(mcp, client)

    @mcp.tool(
        name="get_current_context",
        description="Retrieve current active session context (current user, role, warehouse, database, schema, and account).",
    )
    async def snowflake_get_current_context() -> dict[str, Any]:
        """Get session context."""
        try:
            sql = (
                "SELECT CURRENT_USER() AS user, CURRENT_ROLE() AS role, "
                "CURRENT_WAREHOUSE() AS warehouse, CURRENT_DATABASE() AS database, "
                "CURRENT_SCHEMA() AS schema, CURRENT_ACCOUNT() AS account, "
                "CURRENT_VERSION() AS version"
            )
            res = client.execute_query(sql)
            data = res.get("data", [])
            ctx = data[0] if data else {}
            return {
                "status": "success",
                "active_profile": client.config.connection_name or "custom",
                "context": ctx,
            }
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="list_connections",
        description="List available connection profiles configured in ~/.snowflake/connections.toml and show active profile.",
    )
    async def snowflake_list_connections() -> dict[str, Any]:
        """List available local Snowflake connection profiles."""
        try:
            profiles = SnowflakeConfig.list_available_connections()
            return {
                "status": "success",
                "active_profile": client.config.connection_name or "custom",
                "available_profiles": profiles,
            }
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="use_connection",
        description="Dynamically switch the active Snowflake session to a different connection profile from ~/.snowflake/connections.toml.",
    )
    async def snowflake_use_connection(connection_name: str, ctx: Context) -> dict[str, Any]:
        """Switch active connection profile on the fly.

        When the switch changes the active profile or its read-only state, clients are told the
        tool list changed (``notifications/tools/list_changed``), because a read-only profile
        hides the mutating tools. A switch that fails part way can still have changed the active
        profile, so the notice follows the state, not the outcome. A switch to the same profile
        and state sends nothing.
        """
        before = _tool_list_state(client.config)
        failure: BaseException | None = None
        result: dict[str, Any] = {}
        try:
            new_cfg = client.switch_connection(connection_name=connection_name)
            result = {
                "status": "success",
                "message": f"Successfully switched active Snowflake connection to '{connection_name}'.",
                "account": new_cfg.account,
                "user": new_cfg.user,
                "role": new_cfg.role,
                "warehouse": new_cfg.warehouse,
            }
        except Exception as e:
            failure = status_error(e)
        if _tool_list_state(client.config) != before:
            await _notify_tools_changed(mcp, ctx)
        if failure is not None:
            raise failure from None
        return result

    @mcp.tool(
        name="list_roles",
        description=f"List roles available in the Snowflake account. {QUOTED_NAME_NOTE}",
    )
    async def snowflake_list_roles(
        pattern: str | None = None,
    ) -> dict[str, Any]:
        """List roles."""
        try:
            sql = f"SHOW ROLES LIKE {quote_literal(pattern)}" if pattern else "SHOW ROLES"
            res = client.execute_query(sql)
            return {"status": "success", "roles": with_quoted_names(res.get("data", []))}
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="describe_role",
        description=f"Describe role properties and assigned grants. {EXACT_NAME_NOTE}",
    )
    async def snowflake_describe_role(
        role_name: str,
    ) -> dict[str, Any]:
        """Describe role via ``SHOW ROLES LIKE``.

        A double-quoted *role_name* (as a list tool's ``quoted_name``) is unquoted and sent to
        ``LIKE`` as is, and only the rows whose name equals it exactly, case-sensitively, are
        kept; if there are none, the call fails with a not-found error. Any other value keeps the
        case-insensitive ``LIKE`` lookup and returns every row it matched.

        Row cap: ``SHOW ... LIKE`` treats ``_`` and ``%`` as wildcards with no documented escape
        (https://docs.snowflake.com/en/sql-reference/sql/show-roles), so a name containing them
        can match more roles than the one asked for. Only the first ``max_rows`` rows (1,000 by
        default) are read, and ``SHOW`` returns at most 10,000 rows, so in an account with that
        many look-alike names the target can be cut off and reported as not found.
        """
        try:
            pattern, exact = show_like_name(role_name)
            sql = f"SHOW ROLES LIKE {quote_literal(pattern)}"
            res = client.execute_query(sql)
            data = res.get("data", [])
            if exact is not None:
                data = exact_show_rows(data, exact)
                if not data:
                    raise show_not_found("Role", exact)
            return {"status": "success", "role": role_name, "details": data}
        except Exception as e:
            failure = ident_error(e)
        raise failure from None

    @mcp.tool(
        name="create_role",
        description="Create a new role in Snowflake.",
    )
    async def snowflake_create_role(
        role_name: Identifier,
        comment: str | None = None,
        if_not_exists: bool = True,
    ) -> dict[str, Any]:
        """Create role."""
        if client.config.read_only:
            raise SafetyViolationError("Denied in read-only mode.")
        try:
            exists_clause = "IF NOT EXISTS " if if_not_exists else ""
            comm_clause = f" COMMENT = {quote_literal(comment)}" if comment else ""
            sql = f"CREATE ROLE {exists_clause}{quote_ident(role_name)}{comm_clause}"
            res = client.execute_query(sql)
            return {"status": "success", "role": role_name, "result": res.get("data")}
        except Exception as e:
            failure = ident_error(e)
        raise failure from None

    @mcp.tool(
        name="drop_role",
        description="Drop a role in Snowflake. Requires confirmation.",
    )
    async def snowflake_drop_role(
        role_name: Identifier,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Drop role."""
        if client.config.read_only:
            raise SafetyViolationError("Denied in read-only mode.")
        if not confirm:
            message = f"Destructive: To drop role '{role_name}', set confirm=True."
            raise SafetyViolationError(message, status="requires_confirmation")
        try:
            sql = f"DROP ROLE IF EXISTS {quote_ident(role_name)}"
            res = client.execute_query(sql)
            return drop_result({"status": "success", "role": role_name, "result": res.get("data")})
        except Exception as e:
            failure = ident_error(e)
        raise failure from None

    @mcp.tool(
        name="list_users",
        description=f"List users in the Snowflake account with login status and default roles. {QUOTED_NAME_NOTE}",
    )
    async def snowflake_list_users(
        pattern: str | None = None,
    ) -> dict[str, Any]:
        """List users."""
        try:
            sql = f"SHOW USERS LIKE {quote_literal(pattern)}" if pattern else "SHOW USERS"
            res = client.execute_query(sql)
            return {"status": "success", "users": with_quoted_names(res.get("data", []))}
        except Exception as e:
            failure = status_error(e)
        raise failure from None

    @mcp.tool(
        name="describe_user",
        description="Describe user properties, email, disabled status, and default warehouse/role.",
    )
    async def snowflake_describe_user(
        user_name: Identifier,
    ) -> dict[str, Any]:
        """Describe user."""
        try:
            sql = f"DESCRIBE USER {quote_ident(user_name)}"
            res = client.execute_query(sql)
            return {"status": "success", "user": user_name, "details": res.get("data", [])}
        except Exception as e:
            failure = ident_error(e)
        raise failure from None

    @mcp.tool(
        name="create_user",
        description="Create a new Snowflake user with default role and warehouse.",
    )
    async def snowflake_create_user(
        user_name: Identifier,
        password: str | None = None,
        default_role: OptionalIdentifier = None,
        default_warehouse: OptionalIdentifier = None,
        comment: str | None = None,
        if_not_exists: bool = True,
    ) -> dict[str, Any]:
        """Create user."""
        if client.config.read_only:
            raise SafetyViolationError("Denied in read-only mode.")
        try:
            exists_clause = "IF NOT EXISTS " if if_not_exists else ""
            pwd_clause = f" PASSWORD = {quote_literal(password)}" if password else ""
            role_clause = f" DEFAULT_ROLE = {quote_ident(default_role)}" if default_role else ""
            wh_clause = f" DEFAULT_WAREHOUSE = {quote_ident(default_warehouse)}" if default_warehouse else ""
            comm_clause = f" COMMENT = {quote_literal(comment)}" if comment else ""
            sql = (
                f"CREATE USER {exists_clause}{quote_ident(user_name)}{pwd_clause}{role_clause}{wh_clause}{comm_clause}"
            )
            res = client.execute_query(sql)
            return {"status": "success", "user": user_name, "result": res.get("data")}
        except Exception as e:
            # Redact raw password from exception string if present
            err_msg = str(e)
            if password:
                err_msg = err_msg.replace(password, "[REDACTED]")
            failure = status_error(err_msg)
        raise failure from None

    @mcp.tool(
        name="list_grants_to_role",
        description=(
            "List privileges granted to a specific role. Set include_hierarchy to append "
            "INCLUDE HIERARCHY. https://docs.snowflake.com/en/sql-reference/sql/show-grants"
        ),
    )
    async def snowflake_list_grants_to_role(
        role_name: Identifier,
        include_hierarchy: bool = False,
    ) -> dict[str, Any]:
        """``SHOW GRANTS TO ROLE <role> [ INCLUDE HIERARCHY ]``.

        https://docs.snowflake.com/en/sql-reference/sql/show-grants
        """
        if not isinstance(include_hierarchy, bool):
            raise status_error("include_hierarchy must be a boolean.")
        try:
            sql = f"SHOW GRANTS TO ROLE {quote_ident(role_name)}"
            if include_hierarchy:
                sql += " INCLUDE HIERARCHY"
            res = client.execute_query(sql)
            return {"status": "success", "role": role_name, "grants": res.get("data", [])}
        except Exception as e:
            failure = ident_error(e)
        raise failure from None

    @mcp.tool(
        name="list_grants_to_user",
        description=(
            "List roles granted to a specific user. Set include_hierarchy to append "
            "INCLUDE HIERARCHY. https://docs.snowflake.com/en/sql-reference/sql/show-grants"
        ),
    )
    async def snowflake_list_grants_to_user(
        user_name: Identifier,
        include_hierarchy: bool = False,
    ) -> dict[str, Any]:
        """``SHOW GRANTS TO USER <user> [ INCLUDE HIERARCHY ]``.

        https://docs.snowflake.com/en/sql-reference/sql/show-grants
        """
        if not isinstance(include_hierarchy, bool):
            raise status_error("include_hierarchy must be a boolean.")
        try:
            sql = f"SHOW GRANTS TO USER {quote_ident(user_name)}"
            if include_hierarchy:
                sql += " INCLUDE HIERARCHY"
            res = client.execute_query(sql)
            return {"status": "success", "user": user_name, "grants": res.get("data", [])}
        except Exception as e:
            failure = ident_error(e)
        raise failure from None
