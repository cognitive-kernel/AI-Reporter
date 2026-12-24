from types import SimpleNamespace

import pytest

from app.sqlserver.connection import SqlServerCredentials, connect


def _credentials():
    return SqlServerCredentials(
        host="localhost",
        database="sample",
        username="readonly",
        password="not-a-real-secret",
    )


def test_connect_separates_login_timeout_from_query_timeout(monkeypatch):
    connection = SimpleNamespace(timeout=None)
    calls = {}

    def fake_connect(connection_string, *, timeout, autocommit):
        calls.update(
            connection_string=connection_string,
            timeout=timeout,
            autocommit=autocommit,
        )
        return connection

    monkeypatch.setitem(
        __import__("sys").modules,
        "pyodbc",
        SimpleNamespace(connect=fake_connect),
    )

    result = connect(_credentials(), timeout=10, query_timeout=60)

    assert result is connection
    assert calls["timeout"] == 10
    assert calls["autocommit"] is True
    assert connection.timeout == 60
    assert "ApplicationIntent=ReadOnly" in calls["connection_string"]


@pytest.mark.parametrize(
    ("timeout", "query_timeout"),
    [(0, 60), (10, 0), (-1, 60), (10, -1)],
)
def test_connect_rejects_non_positive_timeouts(timeout, query_timeout):
    with pytest.raises(ValueError, match="timeouts must be positive"):
        connect(_credentials(), timeout=timeout, query_timeout=query_timeout)


def test_connection_exception_does_not_disclose_password_or_connection_string(monkeypatch):
    from app.sqlserver.connection import SqlServerError

    secret = "highly-sensitive-password"

    def failing_connect(connection_string, *, timeout, autocommit):
        assert secret in connection_string
        raise RuntimeError(f"driver rejected password {secret}")

    monkeypatch.setitem(
        __import__("sys").modules,
        "pyodbc",
        SimpleNamespace(connect=failing_connect),
    )
    credentials = SqlServerCredentials(
        host="localhost",
        database="sample",
        username="readonly",
        password=secret,
    )

    with pytest.raises(SqlServerError) as error:
        connect(credentials)

    assert secret not in str(error.value)
    assert "RuntimeError" in str(error.value)
