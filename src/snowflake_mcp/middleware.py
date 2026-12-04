"""Gateway middleware for the Snowflake MCP server.

``ParentAuditMiddleware`` is the outermost layer: it times each request,
redacts exception arguments, and re-raises the same exception. Protocol
errors stay protocol errors. ``ReadOnlyGateMiddleware`` blocks mutating
``tools/call`` requests while read-only mode is on. ``ErrorHandlingMiddleware``
stays inside those layers and redacts tool-result payloads.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from fastmcp.exceptions import DisabledError, NotFoundError, ValidationError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError as PydanticValidationError

from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import read_only_enabled
from snowflake_mcp.errors import SafetyViolationError, redact_error_payload, redact_error_value, redact_message

logger = logging.getLogger("snowflake_mcp")

# Exposed wire names and bare local names for every tool whose readOnlyHint is not True.
MUTATING_TOOLS: set[str] = set()
_NAMESPACE_PREFIXES: tuple[str, ...] = ()

# These must reach FastMCP's own handlers. Wrapping them (for example turning
# NotFoundError into ToolError) becomes JSON-RPC -32603 "Internal server error".
_PROTOCOL_ERRORS = (
    NotFoundError,
    DisabledError,
    ValidationError,
    PydanticValidationError,
    MCPError,
)


def _with_message(exc: BaseException, message: str) -> BaseException:
    """A same-type exception carrying ``message`` (``RuntimeError`` if the type refuses it)."""
    try:
        return type(exc)(message)
    except Exception:
        return RuntimeError(message)


def _redacted_exception(exc: Exception) -> Exception:
    """Return ``exc`` unchanged, or a same-type copy whose message is redacted."""
    redacted = redact_message(str(exc))
    if redacted == str(exc):
        return exc
    copy = _with_message(exc, redacted)
    return copy if isinstance(copy, Exception) else RuntimeError(redacted)


def _redacted_chain(
    exc: BaseException,
    seen: frozenset[int] = frozenset(),
    memo: dict[int, BaseException] | None = None,
) -> BaseException:
    """Return ``exc`` unchanged, or a copy whose message, notes and whole chain are redacted.

    ``__cause__``, ``__context__``, the sub-exceptions of an exception group and
    ``__notes__`` are all covered, because a formatted traceback prints every one of them.
    The original is never mutated. An exception reached twice (say as both cause and
    context) is copied once and shared, and a link back into the chain (a cycle) is
    dropped from the copy.
    """
    if memo is None:
        memo = {}
    if id(exc) in memo:
        return memo[id(exc)]
    seen = seen | {id(exc)}

    def walk(linked: BaseException | None) -> BaseException | None:
        if linked is None or id(linked) in seen:
            return None
        return _redacted_chain(linked, seen, memo)

    cause = walk(exc.__cause__)
    context = walk(exc.__context__)
    group = exc if isinstance(exc, BaseExceptionGroup) else None
    message = group.message if group is not None else str(exc)
    redacted = redact_message(message)
    children: list[BaseException] = []
    if group is not None:
        for child in group.exceptions:
            children.append(walk(child) or RuntimeError("cyclic exception reference removed"))
    notes = getattr(exc, "__notes__", None)
    safe_notes = [redact_message(str(note)) for note in notes] if isinstance(notes, list) else None
    unchanged = (
        redacted == message
        and cause is exc.__cause__
        and context is exc.__context__
        and (group is None or all(new is old for new, old in zip(children, group.exceptions, strict=True)))
        and safe_notes == notes
    )
    if unchanged:
        memo[id(exc)] = exc
        return exc
    copy: BaseException
    if group is not None:
        try:
            copy = type(group)(redacted, children)
        except Exception:
            copy = BaseExceptionGroup(redacted, children)
    else:
        copy = _with_message(exc, redacted)
    copy.__cause__ = cause
    copy.__context__ = context
    copy.__suppress_context__ = exc.__suppress_context__
    if safe_notes is not None:
        copy.__notes__ = safe_notes
    copy = copy.with_traceback(exc.__traceback__)
    memo[id(exc)] = copy
    return copy


def _redact_text(text: str, *, is_error: bool) -> str:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, (dict, list)):
        redacted = redact_error_value(parsed) if is_error else redact_error_payload(parsed)
        if redacted != parsed:
            return json.dumps(redacted)
        return text
    if is_error:
        return redact_message(text)
    return text


class RedactingLogFilter(logging.Filter):
    """Redact a record's message and exception before any handler formats it.

    FastMCP logs a tool's escaped exception, traceback included, inside the tool layer,
    before any middleware sees it (``Error calling tool ...``). This filter rewrites the
    message with ``redact_message`` and swaps ``exc_info`` for a redacted copy of the
    exception and every exception chained to it (the traceback frames stay), so the user,
    account and secrets never reach a log handler.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        safe = redact_message(message)
        if safe != message:
            record.msg = safe
            record.args = None
        exc = record.exc_info[1] if record.exc_info else None
        if exc is not None:
            rewritten = _redacted_chain(exc)
            if rewritten is not exc:
                record.exc_info = (type(rewritten), rewritten, exc.__traceback__)
                record.exc_text = None
        return True


_FASTMCP_TOOL_LOGGER = "fastmcp.server.server"


def install_log_redaction() -> None:
    """Attach ``RedactingLogFilter`` to FastMCP's tool-call logger once."""
    target = logging.getLogger(_FASTMCP_TOOL_LOGGER)
    if not any(isinstance(existing, RedactingLogFilter) for existing in target.filters):
        target.addFilter(RedactingLogFilter())


def redact_tool_result(result: Any) -> Any:
    """Redact secrets in a tool result. Non-tool results pass through.

    ``call_tool`` compatibility wrapping can hand middleware a ``CallToolResult``
    instead of a ``ToolResult``. Both carry the same content fields.
    """
    if isinstance(result, dict):
        return redact_error_payload(result)
    if not isinstance(result, (ToolResult, CallToolResult)):
        return result
    changed = False
    is_error = bool(result.is_error)
    if result.structured_content is not None:
        redacted_structured = (
            redact_error_value(result.structured_content)
            if is_error
            else redact_error_payload(result.structured_content)
        )
        if redacted_structured != result.structured_content:
            result.structured_content = redacted_structured
            changed = True
    new_content = []
    for block in result.content:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            redacted_text = _redact_text(text, is_error=is_error)
            if redacted_text != text:
                block = TextContent(type="text", text=redacted_text)
                changed = True
        new_content.append(block)
    if changed:
        result.content = new_content
        if isinstance(result, ToolResult):
            result._raw_mcp_result = None
    return result


def bare_tool_name(name: str) -> str:
    """Strip a mounted domain prefix, leaving the local tool name."""
    for prefix in _NAMESPACE_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def record_mutating_tools(tools: Mapping[str, Any], namespaces: Iterable[str]) -> None:
    """Union non-read-only tools into ``MUTATING_TOOLS``.

    Each entry is stored under the exposed name (``queries_execute_dml``) and
    the bare local name (``execute_dml``).
    """
    global _NAMESPACE_PREFIXES
    prefixes = tuple(f"{name}_" for name in sorted(set(namespaces), key=len, reverse=True))
    if prefixes:
        _NAMESPACE_PREFIXES = prefixes
    for name, component in tools.items():
        annotations = getattr(component, "annotations", None)
        if annotations is not None and annotations.read_only_hint is True:
            continue
        MUTATING_TOOLS.add(name)
        MUTATING_TOOLS.add(bare_tool_name(name))


class ParentAuditMiddleware(Middleware):
    """Outermost audit log. Rewrites exception args in place and re-raises."""

    async def on_message(
        self,
        context: MiddlewareContext[Any],
        call_next: CallNext[Any, Any],
    ) -> Any:
        start = time.perf_counter()
        method = getattr(context, "method", "unknown")
        message = getattr(context, "message", None)
        tool_name = getattr(message, "name", None) if message is not None else None
        target = f"{method}:{tool_name}" if tool_name else method

        logger.debug("MCP request received: %s", target)
        try:
            result = await call_next(context)
        except Exception as exc:
            duration_ms = (time.perf_counter() - start) * 1000.0
            logger.error(
                "MCP request failed: %s in %.2fms: %s",
                target,
                duration_ms,
                redact_message(str(exc)),
            )
            if exc.args:
                exc.args = tuple(redact_message(arg) if isinstance(arg, str) else arg for arg in exc.args)
            raise
        duration_ms = (time.perf_counter() - start) * 1000.0
        logger.debug("MCP request completed: %s in %.2fms", target, duration_ms)
        return result


class ReadOnlyGateMiddleware(Middleware):
    """Block mutating tools/call requests while read-only mode is on.

    The catalog is fixed from the startup config, so this gate is what enforces a
    read-only connection that becomes active later. A refused call names only the
    cause and the tool, never a connection name, account, user, role or warehouse.

    ``conceal`` records tools the active profile removed. Those names stay in
    ``MUTATING_TOOLS`` but must surface as unknown tools, not as a read-only denial.

    ``config`` is the startup config. Startup read-only (``--readonly``, the
    ``readonly`` profile, ``SNOWFLAKE_MCP_READONLY`` or ``read_only`` in the startup
    connection) always wins and is checked first. ``active_config`` returns the config
    of the active connection, so a ``governance_use_connection`` switch to a
    ``read_only`` connection also refuses writes at call time. That switch never
    changes ``tools/list``.
    """

    def __init__(
        self,
        config: SnowflakeConfig,
        active_config: Callable[[], SnowflakeConfig] | None = None,
    ) -> None:
        self._config = config
        self._active_config = active_config
        self._concealed: set[str] = set()

    def conceal(self, name: str) -> None:
        """Remember a tool this profile removed from the catalog."""
        self._concealed.add(name)

    def _startup_read_only(self) -> bool:
        return read_only_enabled(self._config)

    def _active_read_only(self) -> bool:
        return self._active_config is not None and read_only_enabled(self._active_config())

    def enabled(self) -> bool:
        """True while the startup config or the active connection is read-only."""
        return self._startup_read_only() or self._active_read_only()

    def _read_only_enabled(self) -> bool:
        return self.enabled()

    def _denial(self, tool_name: str) -> str:
        """Build the refusal text from the cause and the tool name alone."""
        if self._startup_read_only():
            return (
                "Denied in read-only mode (startup read-only: --readonly, --profile readonly, "
                f"SNOWFLAKE_MCP_READONLY=1 or read_only in the startup connection); tool '{tool_name}' blocked."
            )
        message = (
            f"Denied in read-only mode (the active connection's profile is read_only); tool '{tool_name}' blocked."
        )
        if bare_tool_name(tool_name) == "use_connection":
            message += (
                " Switching is blocked while a read-only connection is active; restart the server to change connection."
            )
        return message

    async def on_message(
        self,
        context: MiddlewareContext[Any],
        call_next: CallNext[Any, Any],
    ) -> Any:
        if self._read_only_enabled() and getattr(context, "method", None) == "tools/call":
            message = getattr(context, "message", None)
            tool_name = getattr(message, "name", None) if message is not None else None
            if isinstance(tool_name, str) and tool_name in MUTATING_TOOLS and tool_name not in self._concealed:
                raise SafetyViolationError(self._denial(tool_name))
        return await call_next(context)


class ErrorHandlingMiddleware(Middleware):
    """Redact handler failures without wrapping protocol errors."""

    async def on_message(
        self,
        context: MiddlewareContext[Any],
        call_next: CallNext[Any, Any],
    ) -> Any:
        try:
            result = await call_next(context)
        except _PROTOCOL_ERRORS:
            raise
        except Exception as exc:
            safe = redact_message(str(exc))
            method = getattr(context, "method", None) or "unknown"
            logger.error("MCP request failed method=%s: %s", method, safe)
            rewritten = _redacted_exception(exc)
            if rewritten is exc:
                raise
            raise rewritten from None
        return redact_tool_result(result)
