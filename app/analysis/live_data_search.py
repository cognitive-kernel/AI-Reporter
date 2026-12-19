"""Bounded, parameterized search over actual SQL Server text data.

Only query terms and catalog-derived identifiers enter SQL. Raw database values
never leave SQL Server; results contain match flags and object identities only.
"""
import time

from app.analysis.data_profiler import SENSITIVE_NAME, TEXT_TYPES
from app.sqlserver.query import execute_select


MAX_DATA_SEARCH_TERMS = 6
MAX_COLUMNS_PER_TABLE = 200
DEFAULT_SCAN_BUDGET_SECONDS = 180
DEFAULT_QUERY_TIMEOUT_SECONDS = 5


def _quote_identifier(value):
    text = str(value or "")
    if not text or any(char in text for char in "\x00\r\n"):
        raise ValueError("Invalid SQL identifier")
    return "[" + text.replace("]", "]]") + "]"


def _normalize_search_value(value):
    return str(value or "").replace("ي", "ی").replace("ك", "ک").lower()


def _eligible_text_columns(table, apply_limit=True):
    columns = []
    for column in table.get("columns", []):
        if not isinstance(column, dict):
            continue
        name = str(column.get("column") or "")
        data_type = str(column.get("data_type") or "").casefold()
        if not name or data_type not in TEXT_TYPES:
            continue
        if SENSITIVE_NAME.search(name):
            continue
        columns.append(column)
    return columns[:MAX_COLUMNS_PER_TABLE] if apply_limit else columns


def search_profiled_data_for_terms(
    connection,
    profile,
    terms,
    timeout=DEFAULT_QUERY_TIMEOUT_SECONDS,
    max_elapsed_seconds=DEFAULT_SCAN_BUDGET_SECONDS,
    snapshot=None,
):
    """Search every eligible profiled text column using live, read-only SQL.

    The query performs one aggregate scan per table. It returns per-column and
    per-term boolean evidence only; it never returns matching data values.
    A budget/permission/timeout failure is reported as incomplete coverage.
    """
    normalized_terms = []
    seen = set()
    for term in terms or []:
        value = _normalize_search_value(term).strip()
        if len(value) < 2 or value in seen:
            continue
        if any(ord(char) < 32 for char in value):
            continue
        seen.add(value)
        normalized_terms.append(value[:200])
        if len(normalized_terms) >= MAX_DATA_SEARCH_TERMS:
            break

    if not normalized_terms:
        return {
            "method": "live_parameterized_text_data_search_v1",
            "status": "no_search_terms",
            "terms_used": [],
            "eligible_table_count": 0,
            "scanned_table_count": 0,
            "matched_table_count": 0,
            "failed_table_count": 0,
            "complete": False,
            "matches": [],
            "raw_values_disclosed": False,
        }

    catalog = (snapshot or {}).get("catalog", {})
    catalog_columns = catalog.get("columns", [])
    catalog_tables = catalog.get("table_details", [])
    catalog_column_metadata_available = bool(catalog_columns)
    catalog_table_metadata_available = bool(catalog_tables)
    identity_map = (profile or {}).get("table_identity_map", {})
    id_by_identity = {
        (str(value.get("schema") or "").casefold(),
         str(value.get("table") or "").casefold()): str(table_id)
        for table_id, value in identity_map.items()
        if isinstance(value, dict)
    }
    catalog_by_table = {}
    for column in catalog_columns:
        key = (
            str(column.get("schema_name") or "").casefold(),
            str(column.get("object_name") or "").casefold(),
        )
        catalog_by_table.setdefault(key, []).append({
            "column": column.get("column_name"),
            "data_type": column.get("data_type"),
        })

    tables = []
    incomplete_profile_tables = 0
    column_scan_truncated_tables = 0
    if catalog_tables:
        table_sources = []
        for item in catalog_tables:
            schema = str(item.get("schema_name") or "")
            table_name = str(item.get("table_name") or "")
            if not schema or not table_name:
                continue
            key = (schema.casefold(), table_name.casefold())
            columns = catalog_by_table.get(key)
            if columns is None:
                incomplete_profile_tables += 1
                columns = []
            table_sources.append({
                "table_id": id_by_identity.get(key, f"CAT:{schema}.{table_name}"),
                "schema": schema,
                "table": table_name,
                "columns": columns,
            })
    else:
        # Fallback is useful for unit tests/older snapshots, but cannot prove
        # complete database-wide coverage because the full catalog is absent.
        table_sources = []
        for item in (profile or {}).get("tables", []):
            if not isinstance(item, dict) or not item.get("table_id"):
                continue
            identity = identity_map.get(str(item["table_id"])) or {}
            schema = str(item.get("schema") or identity.get("schema") or "")
            table_name = str(item.get("table") or identity.get("table") or "")
            if schema and table_name:
                table_sources.append({
                    **item, "schema": schema, "table": table_name,
                })
                if item.get("column_profile_truncated"):
                    incomplete_profile_tables += 1

    for scan_item in table_sources:
        all_eligible_columns = _eligible_text_columns(scan_item, apply_limit=False)
        if len(all_eligible_columns) > MAX_COLUMNS_PER_TABLE:
            column_scan_truncated_tables += 1
        if all_eligible_columns:
            tables.append(scan_item)
    started = time.monotonic()
    matches, failures = [], []
    scanned = 0
    budget_exhausted = False
    connection.timeout = max(1, min(int(timeout), DEFAULT_QUERY_TIMEOUT_SECONDS))

    for table in tables:
        if time.monotonic() - started >= max(1, int(max_elapsed_seconds)):
            budget_exhausted = True
            break
        columns = _eligible_text_columns(table)
        expressions, parameters, aliases = [], [], []
        for column_index, column in enumerate(columns):
            column_sql = _quote_identifier(column["column"])
            normalized_column = (
                "REPLACE(REPLACE(LOWER(TRY_CONVERT(nvarchar(max), "
                + column_sql + ")), N'ي', N'ی'), N'ك', N'ک')"
            )
            for term_index, term in enumerate(normalized_terms):
                alias = f"m{column_index:03d}_{term_index:02d}"
                expressions.append(
                    "MAX(CASE WHEN CHARINDEX(?, " + normalized_column
                    + ") > 0 THEN 1 ELSE 0 END) AS [" + alias + "]"
                )
                parameters.append(term)
                aliases.append((alias, column["column"], term))

        if not expressions:
            continue
        sql = (
            "SELECT " + ", ".join(expressions)
            + " FROM " + _quote_identifier(table["schema"])
            + "." + _quote_identifier(table["table"])
        )
        scanned += 1
        try:
            result = execute_select(
                connection, sql, max_rows=1,
                timeout=connection.timeout, parameters=parameters,
            )
            row = result["rows"][0] if result.get("rows") else {}
        except Exception as exc:
            failures.append({
                "table_id": str(table["table_id"]),
                "error_type": type(exc).__name__,
            })
            continue

        by_column = {}
        for alias, column_name, term in aliases:
            if row.get(alias):
                by_column.setdefault(column_name, []).append(term)
        if by_column:
            matches.append({
                "table_id": str(table["table_id"]),
                "schema": str(table["schema"]),
                "table": str(table["table"]),
                "matched_columns": [
                    {"column": name, "matched_terms": sorted(set(found_terms))}
                    for name, found_terms in sorted(by_column.items())
                ],
                "matched_terms": sorted({
                    term for found_terms in by_column.values() for term in found_terms
                }),
                "evidence": "live_sql_text_value_match",
                "raw_values_disclosed": False,
            })

    elapsed = time.monotonic() - started
    complete = (
        not budget_exhausted and not failures and scanned == len(tables)
        and incomplete_profile_tables == 0 and column_scan_truncated_tables == 0
        and catalog_column_metadata_available and catalog_table_metadata_available
    )
    return {
        "method": "live_parameterized_text_data_search_v1",
        "status": "complete" if complete else "partial",
        "terms_used": normalized_terms,
        "eligible_table_count": len(tables),
        "scanned_table_count": scanned,
        "matched_table_count": len(matches),
        "failed_table_count": len(failures),
        "incomplete_profile_table_count": incomplete_profile_tables,
        "catalog_column_metadata_available": catalog_column_metadata_available,
        "catalog_table_metadata_available": catalog_table_metadata_available,
        "column_scan_truncated_table_count": column_scan_truncated_tables,
        "failures": failures[:100],
        "budget_exhausted": budget_exhausted,
        "elapsed_seconds": round(elapsed, 3),
        "complete": complete,
        "matches": matches,
        "raw_values_disclosed": False,
        "search_policy": {
            "text_columns_only": True,
            "sensitive_name_columns_excluded": True,
            "max_terms": MAX_DATA_SEARCH_TERMS,
            "max_columns_per_table": MAX_COLUMNS_PER_TABLE,
            "parameterized_terms": True,
            "raw_values_returned": False,
        },
    }
