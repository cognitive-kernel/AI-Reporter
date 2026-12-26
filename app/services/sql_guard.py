"""Domain boundary for fail-closed read-only SQL validation."""
from app.security import validate_read_only_query
from app.analysis.query_reference_validator import validate_query_references
from app.observability import observe_sql_guard_rejection


class SqlGuard:
    def validate_read_only(self, sql: str) -> str:
        try:
            return validate_read_only_query(sql)
        except ValueError:
            observe_sql_guard_rejection()
            raise

    def validate_references(self, sql: str, snapshot: dict) -> str:
        return validate_query_references(sql, snapshot)
