"""``SnowflakeClient._connect`` keeps the real class of a connector failure.

``map_connector_error`` decides which failures become a local ``SnowflakeMCPError``
(authentication and token errors, throttling). Any other failure, such as a network error
or a timeout, reaches the caller as the exception the connector raised, not as an
``AuthenticationError``. Offline only: ``snowflake.connector.connect`` is patched.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from fastmcp import Client
from snowflake.connector.errors import (
    ForbiddenError,
    OperationalError,
    ProgrammingError,
    RefreshTokenError,
    TokenExpiredError,
    TooManyRequests,
)

from snowflake_mcp import connection as connection_mod
from snowflake_mcp.config import SnowflakeConfig
from snowflake_mcp.connection import SnowflakeClient
from snowflake_mcp.errors import MASK, AuthenticationError, RateLimitError, SnowflakeMCPError
from snowflake_mcp.server import create_server

USER = "ConNeCt_UsEr_5W"
ACCOUNT = "ConNeCtAcCt-R3"

Connect = Callable[[BaseException], SnowflakeClient]


@pytest.fixture
def connect_fails(monkeypatch: pytest.MonkeyPatch) -> Connect:
    def install(error: BaseException) -> SnowflakeClient:
        monkeypatch.setattr(connection_mod.snowflake.connector, "connect", MagicMock(side_effect=error))
        return SnowflakeClient(config=SnowflakeConfig(account=ACCOUNT, user=USER, password="pw-value-7"))

    return install


@pytest.mark.parametrize(
    "error",
    [
        ForbiddenError(),
        TokenExpiredError(),
        RefreshTokenError(),
        ProgrammingError("Incorrect username or password was specified.", errno=390100, send_telemetry=False),
        ProgrammingError("Failed to connect to DB.", errno=250001, send_telemetry=False),
        ProgrammingError("User 'user404' does not exist or the password is wrong.", errno=390100, send_telemetry=False),
    ],
    ids=["forbidden", "token-expired", "refresh-token", "bad-password", "failed-login", "auth-errno-wins"],
)
def test_auth_failure_is_an_authentication_error(connect_fails: Connect, error: Exception) -> None:
    client = connect_fails(error)
    with pytest.raises(AuthenticationError) as caught:
        client.get_connection()
    assert str(caught.value).startswith("Snowflake connection failed:")
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_throttle_keeps_its_mapped_class(connect_fails: Connect) -> None:
    client = connect_fails(TooManyRequests())
    with pytest.raises(RateLimitError) as caught:
        client.get_connection()
    assert not isinstance(caught.value, AuthenticationError)
    assert str(caught.value).startswith("Snowflake connection failed:")


@pytest.mark.parametrize(
    "error",
    [
        OperationalError("Failed to connect to the host: connection refused", errno=250003, send_telemetry=False),
        OperationalError("Could not reach the account endpoint", errno=250001, send_telemetry=False),
        ConnectionError("Connection reset by peer"),
        OSError("Name or service not known"),
    ],
    ids=["operational-refused", "operational-unreachable", "connection-error", "dns-failure"],
)
def test_network_failure_keeps_its_class(connect_fails: Connect, error: Exception) -> None:
    client = connect_fails(error)
    with pytest.raises(type(error)) as caught:
        client.get_connection()
    assert caught.value is error
    assert not isinstance(caught.value, SnowflakeMCPError)


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("timed out"),
        OperationalError("Login request timed out", errno=250001, send_telemetry=False),
        OperationalError("Read timed out", errno=250003, send_telemetry=False),
    ],
    ids=["builtin-timeout", "login-timeout", "read-timeout"],
)
def test_timeout_keeps_its_class(connect_fails: Connect, error: Exception) -> None:
    client = connect_fails(error)
    with pytest.raises(type(error)) as caught:
        client.get_connection()
    assert caught.value is error
    assert not isinstance(caught.value, AuthenticationError)
    assert client._conn is None


def test_a_failed_connect_is_retried_by_the_next_call(monkeypatch: pytest.MonkeyPatch) -> None:
    session = MagicMock()
    session.is_closed.return_value = False
    connect = MagicMock(side_effect=[OperationalError("down", errno=250003, send_telemetry=False), session])
    monkeypatch.setattr(connection_mod.snowflake.connector, "connect", connect)
    client = SnowflakeClient(config=SnowflakeConfig(account=ACCOUNT, user=USER, password="pw-value-7"))
    with pytest.raises(OperationalError):
        client.get_connection()
    assert client.get_connection() is session
    assert connect.call_count == 2


@pytest.mark.asyncio
async def test_network_failure_text_is_masked_at_the_tool_boundary(connect_fails: Connect) -> None:
    text = f"Failed to connect to https://{ACCOUNT.lower()}.snowflakecomputing.com for user {USER.lower()}"
    client = connect_fails(OperationalError(text, errno=250003, send_telemetry=False))
    async with Client(create_server(client=client)) as mcp_client:
        res = await mcp_client.call_tool("queries_query", {"query": "SELECT 1"}, raise_on_error=False)
    assert res.is_error
    body = res.content[0].text
    assert json.loads(body)["status"] == "error"
    assert USER.lower() not in body.lower()
    assert ACCOUNT.lower() not in body.lower()
    assert MASK in body
