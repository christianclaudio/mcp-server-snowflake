"""The active Snowflake user and account never reach logs, tracebacks or tool results.

Connector failures echo the login name and account identifier (``Incorrect username or
password was specified`` with the user, ``https://<account>.snowflakecomputing.com``). The
client registers the active user and account before each connect, including the one a
``use_connection`` switch brings, and every redaction path masks them as whole words in any
case. Offline only: ``snowflake.connector.connect`` is patched.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastmcp import Client
from fastmcp.server.middleware import MiddlewareContext
from snowflake.connector.errors import ProgrammingError

from snowflake_mcp import connection as connection_mod
from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import SnowflakeClient
from snowflake_mcp.errors import MASK, AuthenticationError, redact_error_value, redact_message, register_identity
from snowflake_mcp.middleware import (
    ErrorHandlingMiddleware,
    ParentAuditMiddleware,
    RedactingLogFilter,
    install_log_redaction,
)
from snowflake_mcp.server import create_server

USER = "FoRgE_UsEr_7Q"
ACCOUNT = "FoRgEaCcT-X9"
SWITCH_USER = "SwItCh_UsEr_4K"
SWITCH_ACCOUNT = "SwItChAcCt-Z2"
SENTINELS = (USER, ACCOUNT, SWITCH_USER, SWITCH_ACCOUNT)


def _echo(user: str, account: str) -> str:
    """A connector-style failure that names the user and account in other cases."""
    return (
        f"250001 (08001): Incorrect username or password was specified for user {user.lower()} "
        f"at https://{account.upper()}.snowflakecomputing.com (account {account.swapcase()})."
    )


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    caplog.set_level(logging.DEBUG, logger="snowflake_mcp")
    caplog.set_level(logging.DEBUG, logger="fastmcp")
    yield caplog


def _everything_logged(caplog: pytest.LogCaptureFixture) -> str:
    """``caplog.text`` plus each record's formatted ``exc_info`` traceback."""
    formatter = logging.Formatter()
    parts = [caplog.text]
    for record in caplog.records:
        if record.exc_info:
            parts.append(formatter.formatException(record.exc_info))
    return "\n".join(parts)


def _assert_masked(*texts: str) -> None:
    joined = "\n".join(texts)
    for sentinel in SENTINELS:
        assert sentinel.lower() not in joined.lower()
    assert MASK in joined


def test_whole_word_case_insensitive() -> None:
    register_identity(USER, f"{ACCOUNT}.us-east-2.aws")
    text = f"user {USER.upper()} on {ACCOUNT.lower()}.us-east-2.aws; {USER}x and x{ACCOUNT} stay"
    assert redact_message(text) == f"user {MASK} on {MASK}; {USER}x and x{ACCOUNT} stay"


def test_short_and_blank_values_are_not_registered() -> None:
    register_identity("ab", "  ")
    assert redact_message("ab and blanks stay") == "ab and blanks stay"


def test_env_user_is_masked_before_any_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SNOWFLAKE_USER", USER)
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", ACCOUNT)
    SnowflakeClient()
    assert redact_message(_echo(USER, ACCOUNT)).count(MASK) == 3


def test_toml_user_is_masked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SNOWFLAKE_USER", "SNOWFLAKE_ACCOUNT"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "connections.toml"
    path.write_text(f'[forge]\naccount = "{ACCOUNT}"\nuser = "{USER}"\n', encoding="utf-8")
    SnowflakeClient(config=SnowflakeConfig.from_env_or_config(connection_name="forge", config_path=str(path)))
    _assert_masked(redact_message(_echo(USER, ACCOUNT)))


def test_connect_failure_is_masked_and_drops_the_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    failing = MagicMock(side_effect=ProgrammingError(_echo(USER, ACCOUNT), errno=250001, send_telemetry=False))
    monkeypatch.setattr(connection_mod.snowflake.connector, "connect", failing)
    client = SnowflakeClient(config=SnowflakeConfig(account=ACCOUNT, user=USER, password="pw-value-1"))
    with pytest.raises(AuthenticationError) as caught:
        client.get_connection()
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    _assert_masked(str(caught.value))
    assert str(caught.value).startswith("Snowflake connection failed: 250001")


@pytest.mark.asyncio
async def test_tool_call_failure_is_masked(logs: pytest.LogCaptureFixture) -> None:
    client = SnowflakeClient(config=SnowflakeConfig(account=ACCOUNT, user=USER))
    client.execute_query = MagicMock(side_effect=RuntimeError(_echo(USER, ACCOUNT)))  # type: ignore[method-assign]
    async with Client(create_server(client=client)) as mcp_client:
        res = await mcp_client.call_tool("queries_query", {"query": "SELECT 1"}, raise_on_error=False)
    assert res.is_error
    payload = json.loads(res.content[0].text)
    assert payload["status"] == "error"
    _assert_masked(res.content[0].text, _everything_logged(logs))


@pytest.mark.asyncio
async def test_use_connection_failure_masks_the_new_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, logs: pytest.LogCaptureFixture
) -> None:
    for name in ("SNOWFLAKE_USER", "SNOWFLAKE_ACCOUNT", "SNOWFLAKE_CONNECTIONS_FILE"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "connections.toml"
    path.write_text(
        f'[other]\naccount = "{SWITCH_ACCOUNT}"\nuser = "{SWITCH_USER}"\npassword = "pw-value-2"\n', encoding="utf-8"
    )
    monkeypatch.setenv("SNOWFLAKE_CONNECTIONS_FILE", str(path))
    monkeypatch.setattr(
        connection_mod.snowflake.connector,
        "connect",
        MagicMock(side_effect=RuntimeError(_echo(SWITCH_USER, SWITCH_ACCOUNT) + " " + _echo(USER, ACCOUNT))),
    )
    client = SnowflakeClient(config=SnowflakeConfig(account=ACCOUNT, user=USER))
    async with Client(create_server(client=client)) as mcp_client:
        res = await mcp_client.call_tool(
            "governance_use_connection", {"connection_name": "other"}, raise_on_error=False
        )
    assert res.is_error
    assert client.config.user == USER  # the failed switch changed nothing
    _assert_masked(res.content[0].text, _everything_logged(logs))


@pytest.mark.asyncio
async def test_escaped_value_error_is_masked(logs: pytest.LogCaptureFixture) -> None:
    client = SnowflakeClient(config=SnowflakeConfig(account=ACCOUNT, user=USER))
    mcp = create_server(client=client)

    @mcp.tool(name="forge_escape")
    def forge_escape() -> str:
        raise ValueError(_echo(USER, ACCOUNT))

    async with Client(mcp) as mcp_client:
        res = await mcp_client.call_tool("forge_escape", {}, raise_on_error=False)
    assert res.is_error
    _assert_masked(res.content[0].text, _everything_logged(logs))


def _context() -> MiddlewareContext[Any]:
    return MiddlewareContext(message=SimpleNamespace(name="queries_query"), method="tools/call")


@pytest.mark.asyncio
async def test_parent_audit_masks_identity(logs: pytest.LogCaptureFixture) -> None:
    register_identity(USER, ACCOUNT)

    async def _fail(_context: MiddlewareContext[Any]) -> Any:
        raise RuntimeError(_echo(USER, ACCOUNT))

    with pytest.raises(RuntimeError) as caught:
        await ParentAuditMiddleware().on_message(_context(), _fail)
    _assert_masked(str(caught.value), _everything_logged(logs))


@pytest.mark.asyncio
async def test_error_handling_masks_identity(logs: pytest.LogCaptureFixture) -> None:
    register_identity(USER, ACCOUNT)

    async def _fail(_context: MiddlewareContext[Any]) -> Any:
        raise ValueError(_echo(USER, ACCOUNT))

    with pytest.raises(ValueError) as caught:
        await ErrorHandlingMiddleware().on_message(_context(), _fail)
    assert caught.value.__cause__ is None
    _assert_masked(str(caught.value), _everything_logged(logs))


def test_log_filter_redacts_message_args_and_exception() -> None:
    register_identity(USER, ACCOUNT)
    try:
        raise ValueError(_echo(USER, ACCOUNT))
    except ValueError as exc:
        record = logging.LogRecord(
            "fastmcp.server.server", logging.ERROR, __file__, 1, "for %s", (USER,), (ValueError, exc, exc.__traceback__)
        )
    assert RedactingLogFilter().filter(record)
    assert record.getMessage() == f"for {MASK}"
    assert record.exc_info is not None
    _assert_masked(logging.Formatter().formatException(record.exc_info))


def _filtered_traceback(exc: BaseException) -> str:
    record = logging.LogRecord(
        "fastmcp.server.server", logging.ERROR, __file__, 1, "failed", None, (type(exc), exc, exc.__traceback__)
    )
    assert RedactingLogFilter().filter(record)
    assert record.exc_info is not None
    return logging.Formatter().formatException(record.exc_info)


def test_log_filter_redacts_chained_cause_and_context() -> None:
    register_identity(USER, ACCOUNT)
    try:
        try:
            raise ValueError(_echo(USER, ACCOUNT))
        except ValueError as inner:
            raise RuntimeError("tool failed") from inner
    except RuntimeError as exc:
        caused = exc
    try:
        try:
            raise KeyError(USER)
        except KeyError:
            raise RuntimeError("lookup failed")  # noqa: B904 - the implicit context is the point
    except RuntimeError as exc:
        contexted = exc
    for exc in (caused, contexted):
        text = _filtered_traceback(exc)
        _assert_masked(text)
        assert "failed" in text
    # The originals keep their own messages; only the logged copy is redacted.
    assert str(caused.__cause__) == _echo(USER, ACCOUNT)


def test_log_filter_survives_a_cyclic_chain() -> None:
    register_identity(USER, ACCOUNT)
    first = ValueError(_echo(USER, ACCOUNT))
    second = RuntimeError("wrapper")
    second.__cause__ = first
    first.__context__ = second
    _assert_masked(_filtered_traceback(second))


def test_credential_value_is_masked_whole_before_identities() -> None:
    register_identity(USER, ACCOUNT)
    assert redact_message(f"password={USER}-rest-of-secret") == f"password={MASK}"
    assert redact_message(f"token={ACCOUNT}.tail") == f"token={MASK}"


def test_log_filter_redacts_exception_group_children_and_notes() -> None:
    register_identity(USER, ACCOUNT)
    child = ValueError(_echo(USER, ACCOUNT))
    child.add_note(f"while connecting as {USER}")
    group = ExceptionGroup(f"batch for {ACCOUNT}", [child, KeyError("clean")])
    group.add_note(f"account {ACCOUNT}")
    text = _filtered_traceback(group)
    _assert_masked(text)
    assert "while connecting as" in text
    assert "clean" in text
    # The originals are untouched.
    assert str(child) == _echo(USER, ACCOUNT)
    assert child.__notes__ == [f"while connecting as {USER}"]


class _TaggedGroup(ExceptionGroup):
    """A group subclass whose constructor takes an extra argument."""

    def __new__(cls, tag: str, message: str, excs: list[Exception]) -> _TaggedGroup:
        return super().__new__(cls, message, excs)

    def __init__(self, tag: str, message: str, excs: list[Exception]) -> None:
        super().__init__(message, excs)


def test_log_filter_falls_back_to_a_plain_group_copy() -> None:
    register_identity(USER, ACCOUNT)
    group = _TaggedGroup("tag", f"batch for {USER}", [ValueError(ACCOUNT)])
    text = _filtered_traceback(group)
    _assert_masked(text)
    assert "batch for" in text


def test_log_filter_copies_a_shared_link_once() -> None:
    register_identity(USER, ACCOUNT)
    shared = ValueError(_echo(USER, ACCOUNT))
    top = RuntimeError("wrapper")
    top.__cause__ = shared
    top.__context__ = shared
    record = logging.LogRecord(
        "fastmcp.server.server", logging.ERROR, __file__, 1, "failed", None, (type(top), top, None)
    )
    assert RedactingLogFilter().filter(record)
    assert record.exc_info is not None
    copy = record.exc_info[1]
    assert copy is not None and copy is not top
    assert copy.__cause__ is not None and copy.__cause__ is copy.__context__
    _assert_masked(str(copy.__cause__))


def test_identities_are_masked_in_json_keys() -> None:
    register_identity(USER, ACCOUNT)
    text = redact_message(json.dumps({USER: "grant", "detail": {ACCOUNT: 1}}))
    _assert_masked(text)
    assert json.loads(text) == {MASK: "grant", "detail": {MASK: 1}}
    _assert_masked(json.dumps(redact_error_value({"status": "error", USER: "x"})))


def test_log_filter_leaves_clean_records_alone() -> None:
    clean = ValueError("nothing secret here")
    record = logging.LogRecord(
        "fastmcp.server.server", logging.ERROR, __file__, 1, "plain %s", ("text",), (ValueError, clean, None)
    )
    assert RedactingLogFilter().filter(record)
    assert record.args == ("text",)
    assert record.exc_info is not None and record.exc_info[1] is clean
    bare = logging.LogRecord("fastmcp.server.server", logging.ERROR, __file__, 1, "no exc", None, None)
    assert RedactingLogFilter().filter(bare)


def test_install_log_redaction_is_idempotent() -> None:
    install_log_redaction()
    install_log_redaction()
    target = logging.getLogger("fastmcp.server.server")
    assert sum(isinstance(f, RedactingLogFilter) for f in target.filters) == 1
