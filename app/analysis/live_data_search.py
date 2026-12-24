"""Bounded, parameterized search over actual SQL Server text data.

Only query terms and catalog-derived identifiers enter SQL. Raw database values
never leave SQL Server; results contain matched terms and object identities only.
"""
import time

from app.analysis.data_profiler import SENSITIVE_NAME, TEXT_TYPES
from app.sqlserver.query import execute_select


MAX_DATA_SEARCH_TERMS = 6
MAX_COLUMNS_PER_TABLE = 200
DEFAULT_SCAN_BUDGET_SECONDS = 180
DEFAULT_QUERY_TIMEOUT_SECONDS = 5
MAX_SEARCH_QUERY_LENGTH = 18_000
MAX_SEARCH_UNITS_PER_BATCH = 64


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


def _build_search_query(table, columns, terms):
    """Build one bounded aggregate query; each search term is bound only once."""
    expressions, aliases = [], []
    for column_index, column in enumerate(columns):
        column_sql = "search_data." + _quote_identifier(column["column"])
        normalized_column = (
            "REPLACE(REPLACE(LOWER(TRY_CONVERT(nvarchar(max), "
            + column_sql + ")), N'ي', N'ی'), N'ك', N'ک')"
        )
        alias = f"m{column_index:03d}"
        expressions.append(
            "MAX(CASE WHEN CHARINDEX(search_terms.[term], "
            + normalized_column
            + ") > 0 THEN search_terms.[term] END) AS ["
            + alias + "]"
        )
        aliases.append((alias, column["column"]))

    sql = (
        "SELECT " + ", ".join(expressions)
        + " FROM " + _quote_identifier(table["schema"])
        + "." + _quote_identifier(table["table"]) + " AS search_data"
        + " CROSS JOIN (VALUES "
        + ", ".join("(?)" for _ in terms)
        + ") AS search_terms([term])"
    )
    return sql, aliases


def _search_column_chunks(table, columns, terms):
    """Split wide tables before a generated SELECT reaches the SQL guard limit."""
    chunks, current = [], []
    for column in columns:
        candidate = [*current, column]
        sql, _ = _build_search_query(table, candidate, terms)
        if len(sql) > MAX_SEARCH_QUERY_LENGTH - 512 and current:
            chunks.append(current)
            current = [column]
            single_sql, _ = _build_search_query(table, current, terms)
            if len(single_sql) > MAX_SEARCH_QUERY_LENGTH - 512:
                raise ValueError("A single generated data-search expression exceeds the SQL limit")
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _quote_sql_literal(value):
    """Quote catalog-derived metadata as a Unicode SQL string literal."""
    return "N'" + str(value or "").replace("'", "''") + "'"


def _build_search_batch_query(units, terms):
    """Search multiple table/column chunks in one read-only SQL round trip."""
    max_columns = max(len(unit["columns"]) for unit in units)
    branches = []
    for unit in units:
        table = unit["table"]
        select_items = [
            _quote_sql_literal(unit["unit_id"]) + " AS [scan_unit_id]",
            _quote_sql_literal(table["schema"]) + " AS [matched_schema]",
            _quote_sql_literal(table["table"]) + " AS [matched_table]",
        ]
        for column_index, column in enumerate(unit["columns"]):
            column_sql = "search_data." + _quote_identifier(column["column"])
            normalized_column = (
                "REPLACE(REPLACE(LOWER(TRY_CONVERT(nvarchar(max), "
                + column_sql + ")), N'ي', N'ی'), N'ك', N'ک')"
            )
            select_items.append(
                "MAX(CASE WHEN CHARINDEX(search_terms.[term], "
                + normalized_column
                + ") > 0 THEN search_terms.[term] END) AS ["
                + f"m{column_index:03d}" + "]"
            )
        for column_index in range(len(unit["columns"]), max_columns):
            select_items.append(
                "CAST(NULL AS nvarchar(200)) AS ["
                + f"m{column_index:03d}" + "]"
            )

        branches.append(
            "SELECT " + ", ".join(select_items)
            + " FROM " + _quote_identifier(table["schema"])
            + "." + _quote_identifier(table["table"])
            + " AS search_data CROSS JOIN [search_terms]"
        )

    term_values = ", ".join("(?)" for _ in terms)
    cte = (
        "WITH [search_terms]([term]) AS ("
        "SELECT [term] FROM (VALUES " + term_values
        + ") AS [term_values]([term])) "
    )
    return cte + " UNION ALL ".join(branches)


def search_profiled_data_for_terms(
    connection,
    profile,
    terms,
    timeout=DEFAULT_QUERY_TIMEOUT_SECONDS,
    max_elapsed_seconds=DEFAULT_SCAN_BUDGET_SECONDS,
    snapshot=None,
):
    """Search every eligible profiled text column using live, read-only SQL.

    Each bounded query batch scans multiple table/column chunks. Search terms
    are bound once per statement; output contains matched-term evidence only
    and never returns database cell values.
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
            "scanned_query_count": 0,
            "partial_table_count": 0,
            "matched_table_count": 0,
            "failed_table_count": 0,
            "complete": False,
            "matches": [],
            "raw_values_disclosed": False,
        }

    snapshot_data = snapshot if isinstance(snapshot, dict) else {}
    catalog = snapshot_data.get("catalog") or {}
    catalog_columns = catalog.get("columns") or []
    catalog_tables = (catalog.get("table_details") or []) + (catalog.get("view_details") or [])
    coverage = snapshot_data.get("coverage") or {}
    unavailable_areas = {
        str(item.get("area"))
        for item in (snapshot_data.get("unavailable") or [])
        if isinstance(item, dict) and item.get("area")
    }
    unavailable_areas.update(
        str(value) for value in (coverage.get("unavailable_areas") or [])
    )
    catalog_column_metadata_available = (
        "columns" in catalog and "columns" not in unavailable_areas
    )
    catalog_table_metadata_available = (
        "table_details" in catalog and "table_details" not in unavailable_areas
        and "view_details" in catalog and "view_details" not in unavailable_areas
    )
    catalog_coverage_complete = coverage.get("complete") is True
    identity_map = {
        **((profile or {}).get("table_identity_map") or {}),
        **((profile or {}).get("view_identity_map") or {}),
    }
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
    if catalog_table_metadata_available:
        table_sources = []
        for item in catalog_tables:
            schema = str(item.get("schema_name") or "")
            table_name = str(item.get("table_name") or "")
            if not schema or not table_name:
                incomplete_profile_tables += 1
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
        for item in (
            (profile or {}).get("tables", []) + (profile or {}).get("view_profiles", [])
        ):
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

    query_count = 0
    partial_table_count = 0
    table_states = []
    scan_units = []
    for table_index, table in enumerate(tables):
        try:
            column_chunks = _search_column_chunks(
                table, _eligible_text_columns(table), normalized_terms
            )
        except Exception as exc:
            failures.append({
                "table_id": str(table["table_id"]),
                "error_type": type(exc).__name__,
            })
            table_states.append({
                "table": table, "remaining": 0, "failed": True, "matches": {},
            })
            continue

        state = {
            "table": table,
            "remaining": len(column_chunks),
            "failed": False,
            "matches": {},
        }
        table_states.append(state)
        for chunk_index, columns in enumerate(column_chunks):
            scan_units.append({
                "unit_id": f"{table_index}:{chunk_index}",
                "table_index": table_index,
                "table": table,
                "columns": columns,
            })

    batches = []
    current_batch = []
    for unit in scan_units:
        candidate = [*current_batch, unit]
        candidate_sql = _build_search_batch_query(candidate, normalized_terms)
        if current_batch and (
            len(current_batch) >= MAX_SEARCH_UNITS_PER_BATCH
            or len(candidate_sql) > MAX_SEARCH_QUERY_LENGTH
        ):
            batches.append(current_batch)
            current_batch = [unit]
            single_sql = _build_search_batch_query(current_batch, normalized_terms)
            if len(single_sql) > MAX_SEARCH_QUERY_LENGTH:
                state = table_states[unit["table_index"]]
                state["failed"] = True
                state["remaining"] = max(0, state["remaining"] - 1)
                failures.append({
                    "table_id": str(unit["table"]["table_id"]),
                    "error_type": "QuerySizeLimit",
                })
                current_batch = []
        else:
            current_batch = candidate
    if current_batch:
        batches.append(current_batch)

    pending_batches = list(batches)
    while pending_batches:
        batch = pending_batches.pop(0)
        if time.monotonic() - started >= max(1, int(max_elapsed_seconds)):
            budget_exhausted = True
            break

        sql = _build_search_batch_query(batch, normalized_terms)
        query_count += 1
        try:
            result = execute_select(
                connection,
                sql,
                max_rows=len(batch) + 1,
                timeout=connection.timeout,
                parameters=normalized_terms,
            )
            rows = result.get("rows", [])
            if result.get("truncated") or len(rows) != len(batch):
                raise ValueError("Incomplete result from batched data search")
        except Exception as exc:
            if len(batch) > 1:
                midpoint = len(batch) // 2
                pending_batches[0:0] = [
                    batch[:midpoint],
                    batch[midpoint:],
                ]
                continue

            unit = batch[0]
            state = table_states[unit["table_index"]]
            state["failed"] = True
            state["remaining"] = max(0, state["remaining"] - 1)
            failures.append({
                "table_id": str(unit["table"]["table_id"]),
                "error_type": type(exc).__name__,
            })
            continue

        unit_by_id = {unit["unit_id"]: unit for unit in batch}
        for row in rows:
            unit = unit_by_id.get(str(row.get("scan_unit_id")))
            if unit is None:
                continue
            state = table_states[unit["table_index"]]
            for column_index, column in enumerate(unit["columns"]):
                matched_term = row.get(f"m{column_index:03d}")
                if matched_term:
                    state["matches"].setdefault(
                        column["column"], set()
                    ).add(str(matched_term))
            state["remaining"] = max(0, state["remaining"] - 1)

    scanned = 0
    for state in table_states:
        table_complete = state["remaining"] == 0 and not state["failed"]
        if table_complete:
            scanned += 1
        else:
            partial_table_count += 1

        if state["matches"]:
            table = state["table"]
            matches.append({
                "table_id": str(table["table_id"]),
                "schema": str(table["schema"]),
                "table": str(table["table"]),
                "matched_columns": [
                    {"column": name, "matched_terms": sorted(found_terms)}
                    for name, found_terms in sorted(state["matches"].items())
                ],
                "matched_terms": sorted({
                    term for found_terms in state["matches"].values()
                    for term in found_terms
                }),
                "evidence": "live_sql_text_value_match",
                "table_scan_complete": table_complete,
                "raw_values_disclosed": False,
            })

    elapsed = time.monotonic() - started
    if elapsed >= max(1, int(max_elapsed_seconds)):
        budget_exhausted = True
    complete = (
        not budget_exhausted and not failures and scanned == len(tables)
        and incomplete_profile_tables == 0 and column_scan_truncated_tables == 0
        and catalog_column_metadata_available and catalog_table_metadata_available
        and catalog_coverage_complete
    )
    return {
        "method": "live_parameterized_text_data_search_v1",
        "status": "complete" if complete else "partial",
        "terms_used": normalized_terms,
        "eligible_table_count": len(tables),
        "scanned_table_count": scanned,
        "scanned_query_count": query_count,
        "partial_table_count": partial_table_count,
        "matched_table_count": len(matches),
        "failed_table_count": len({item["table_id"] for item in failures}),
        "incomplete_profile_table_count": incomplete_profile_tables,
        "catalog_column_metadata_available": catalog_column_metadata_available,
        "catalog_table_metadata_available": catalog_table_metadata_available,
        "catalog_coverage_complete": catalog_coverage_complete,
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
            "max_generated_query_length": MAX_SEARCH_QUERY_LENGTH,
            "max_search_units_per_batch": MAX_SEARCH_UNITS_PER_BATCH,
            "terms_parameterized_once_per_query": True,
            "parameterized_terms": True,
            "raw_values_returned": False,
        },
    }
