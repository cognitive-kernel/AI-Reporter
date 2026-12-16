import re
from dataclasses import dataclass


class SqlServerError(RuntimeError):
    pass


@dataclass(frozen=True)
class SqlServerCredentials:
    host: str
    database: str
    username: str
    password: str
    port: int = 1433
    driver: str = "ODBC Driver 18 for SQL Server"
    encrypt: bool = True
    trust_server_certificate: bool = False

    def validate(self):
        for value in (self.database, self.username, self.password, self.driver):
            if not value or any(char in value for char in "\x00\r\n"):
                raise ValueError("Connection fields must be non-empty and contain no control lines")
        if not self.host or not re.fullmatch(r"[A-Za-z0-9_.:\\-]+", self.host):
            raise ValueError("SQL Server host contains unsupported characters")
        if not 1 <= self.port <= 65535:
            raise ValueError("SQL Server port is out of range")


def _odbc_value(value):
    return "{" + value.replace("}", "}}") + "}"


def connect(credentials, timeout=10, query_timeout=60):
    credentials.validate()
    if timeout <= 0 or query_timeout <= 0:
        raise ValueError("Connection and query timeouts must be positive")
    try:
        import pyodbc
    except ImportError as exc:
        raise SqlServerError("pyodbc is not installed") from exc
    server = f"{credentials.host},{credentials.port}"
    parts = [f"DRIVER={_odbc_value(credentials.driver)}", f"SERVER={server}",
        f"DATABASE={_odbc_value(credentials.database)}", f"UID={_odbc_value(credentials.username)}",
        f"PWD={_odbc_value(credentials.password)}",
        f"Encrypt={'yes' if credentials.encrypt else 'no'}",
        f"TrustServerCertificate={'yes' if credentials.trust_server_certificate else 'no'}",
        "ApplicationIntent=ReadOnly", "APP=AI-Reporter"]
    try:
        connection = pyodbc.connect(";".join(parts), timeout=timeout, autocommit=True)
        # Keep login establishment bounded separately from potentially expensive
        # read-only catalog and profiling queries.
        connection.timeout = query_timeout
        return connection
    except Exception as exc:
        raise SqlServerError(f"SQL Server connection failed: {type(exc).__name__}") from exc
