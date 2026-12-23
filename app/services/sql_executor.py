"""Narrow SQL execution boundary; query safety remains a separate guard concern."""
from typing import Any

from app.sqlserver.query import execute_select


class SqlExecutor:
    def execute(
        self, connection: Any, sql: str, *, max_rows: int, timeout: int,
        parameters: list[Any] | None = None,
    ) -> dict[str, Any]:
        return execute_select(
            connection, sql, max_rows, timeout, parameters=parameters or []
        )
