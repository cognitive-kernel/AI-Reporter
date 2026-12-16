from app.security import validate_read_only_query
from app.sqlserver.connection import SqlServerError


def execute_select(connection, sql, max_rows=500, timeout=30, parameters=None):
    safe_sql = validate_read_only_query(sql)
    cursor = connection.cursor()
    try:
        cursor.timeout = timeout
        bound_parameters = tuple(parameters or ())
        if bound_parameters:
            cursor.execute(safe_sql, bound_parameters)
        else:
            cursor.execute(safe_sql)
        if cursor.description is None:
            raise SqlServerError("The query did not return a result set")
        columns = [item[0] for item in cursor.description]
        rows = cursor.fetchmany(max_rows + 1)
        truncated = len(rows) > max_rows
        rows = rows[:max_rows]
        return {"columns": columns, "rows": [dict(zip(columns, row, strict=False)) for row in rows],
                "row_count": len(rows), "truncated": truncated, "sql": safe_sql}
    finally:
        cursor.close()
