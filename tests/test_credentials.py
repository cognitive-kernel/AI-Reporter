import pytest
from app.sqlserver.connection import SqlServerCredentials

def test_valid_credentials():
    SqlServerCredentials("localhost", "db", "reader", "secret").validate()

@pytest.mark.parametrize("host", ["", "server;UID=admin", "server,1433;PWD=bad", "server\nUID=admin"])
def test_rejects_invalid_host(host):
    with pytest.raises(ValueError):
        SqlServerCredentials(host, "db", "reader", "secret").validate()

def test_odbc_values_escape_closing_braces():
    from app.sqlserver.connection import _odbc_value
    assert _odbc_value("a}b") == "{a}}b}"
