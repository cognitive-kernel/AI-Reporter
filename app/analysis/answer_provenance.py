"""Auditable provenance for read-only SQL answers."""
from datetime import datetime, timezone

import sqlglot
from sqlglot import exp


def build_answer_provenance(
    sql, snapshot, snapshot_id=None, result=None, executed_at=None,
    parameter_count=0,
):
    """Describe the exact database snapshot and SQL evidence behind a query result."""
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("A non-empty executed SQL statement is required")
    if isinstance(parameter_count, bool) or not isinstance(parameter_count, int) or parameter_count < 0:
        raise ValueError("parameter_count must be a non-negative integer")
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item is not None]
    except (sqlglot.errors.ParseError, ValueError) as exc:
        raise ValueError("Executed SQL provenance could not be parsed") from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        raise ValueError("Provenance accepts exactly one read-only query")

    tree = statements[0]
    cte_names = {
        str(cte.alias_or_name).casefold()
        for cte in tree.find_all(exp.CTE)
        if cte.alias_or_name
    }
    tables = {}
    for table in tree.find_all(exp.Table):
        name = str(table.name or "").strip()
        if not name or name.casefold() in cte_names:
            continue
        schema = str(table.db or "").strip()
        database = str(table.catalog or "").strip()
        key = (database.casefold(), schema.casefold(), name.casefold())
        tables[key] = {
            "database": database or None,
            "schema": schema or None,
            "table": name,
        }

    columns = {}
    for column in tree.find_all(exp.Column):
        name = str(column.name or "").strip()
        if not name or name == "*":
            continue
        item = {
            "database": str(column.catalog or "").strip() or None,
            "schema": str(column.db or "").strip() or None,
            "table_or_alias": str(column.table or "").strip() or None,
            "column": name,
        }
        key = tuple(str(item[field] or "").casefold()
                    for field in ("database", "schema", "table_or_alias", "column"))
        columns[key] = item

    source = snapshot.get("source", {}) if isinstance(snapshot, dict) else {}
    result = result if isinstance(result, dict) else {}
    timestamp = executed_at or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    return {
        "source": {
            "host": source.get("host"),
            "port": source.get("port"),
            "database": source.get("database"),
        },
        "snapshot_id": snapshot_id,
        "executed_at": timestamp.astimezone(timezone.utc).isoformat(),
        "execution": {
            "row_count": result.get("row_count"),
            "truncated": bool(result.get("truncated", False)),
            "returned_columns": list(result.get("columns") or []),
            "parameter_count": parameter_count,
            "post_query_calculations": result.get("calculation_metadata"),
        },
        "sql": sql,
        "tables": sorted(tables.values(), key=lambda item: (
            (item["database"] or "").casefold(),
            (item["schema"] or "").casefold(),
            item["table"].casefold(),
        )),
        "columns": sorted(columns.values(), key=lambda item: (
            (item["table_or_alias"] or "").casefold(), item["column"].casefold()
        )),
        "limitations": [
            "Table and column references are extracted statically from the executed SQL text.",
            "Dynamic SQL and runtime object resolution are not represented by this provenance.",
            "The database login permissions remain the authoritative read-only security boundary.",
        ],
    }
