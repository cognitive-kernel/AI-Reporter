import pytest
from app.sqlserver.connection import SqlServerCredentials

def test_valid_credentials():
    SqlServerCredentials("localhost", "db", "reader", "secret").validate()

@pytest.mark.parametrize("host", ["", "server\\nUID=admin", "server\\x00"])
def test_rejects_invalid_host(host):
    with pytest.raises(ValueError):
        SqlServerCredentials(host, "db", "reader", "secret").validate()
