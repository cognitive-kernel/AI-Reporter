import re

from app.analysis import live_data_search


class FakeCursorConnection:
    timeout = 0


def test_live_search_uses_parameterized_terms_and_returns_only_column_evidence(monkeypatch):
    captured = {}

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        captured.update(sql=sql, parameters=parameters, max_rows=max_rows, timeout=timeout)
        return {
            "rows": [{"scan_unit_id": "0:0", "m000": "لوله", "m001": "pipe"}],
            "columns": ["m000", "m001"],
        }

    monkeypatch.setattr(live_data_search, "execute_select", fake_execute_select)
    profile = {
        "table_identity_map": {"T00001": {"schema": "dbo", "table": "OpaqueData"}},
        "tables": [{
            "table_id": "T00001",
            "schema": "dbo",
            "table": "OpaqueData",
            "columns": [
                {"column": "C1", "data_type": "nvarchar"},
                {"column": "C2", "data_type": "varchar"},
                {"column": "PasswordValue", "data_type": "nvarchar"},
                {"column": "Amount", "data_type": "decimal"},
            ],
        }],
    }

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["لوله", "pipe"], max_elapsed_seconds=10,
        snapshot={"catalog": {"table_details": [{"schema_name": "dbo", "table_name": "OpaqueData"}], "columns": [
            {"schema_name": "dbo", "object_name": "OpaqueData", "column_name": "C1", "data_type": "nvarchar"},
            {"schema_name": "dbo", "object_name": "OpaqueData", "column_name": "C2", "data_type": "varchar"},
            {"schema_name": "dbo", "object_name": "OpaqueData", "column_name": "PasswordValue", "data_type": "nvarchar"},
            {"schema_name": "dbo", "object_name": "OpaqueData", "column_name": "Amount", "data_type": "decimal"},
        ]}, "coverage": {"complete": True}},
    )

    assert "CHARINDEX(search_terms.[term], " in captured["sql"]
    assert "WITH [search_terms]([term])" in captured["sql"]
    assert "VALUES (?), (?)" in captured["sql"]
    assert "CROSS JOIN [search_terms]" in captured["sql"]
    assert "[dbo].[OpaqueData]" in captured["sql"]
    assert "PasswordValue" not in captured["sql"]
    assert "Amount" not in captured["sql"]
    assert captured["parameters"] == ["لوله", "pipe"]
    assert result["complete"] is True
    assert result["matched_table_count"] == 1
    assert result["matches"][0]["matched_columns"] == [
        {"column": "C1", "matched_terms": ["لوله"]},
        {"column": "C2", "matched_terms": ["pipe"]},
    ]
    assert "raw_values" not in result["matches"][0]
    assert "values" not in result["matches"][0]


def test_live_search_uses_full_catalog_columns_instead_of_truncated_profile():
    class Connection:
        timeout = 0

    calls = []

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        calls.append(sql)
        return {"rows": [{"scan_unit_id": "0:0", "m000": "term"}], "columns": ["m000"]}

    original = live_data_search.execute_select
    live_data_search.execute_select = fake_execute_select
    try:
        profile = {
            "table_identity_map": {"T1": {"schema": "dbo", "table": "T"}},
            "tables": [{
                "table_id": "T1", "schema": "dbo", "table": "T",
                "columns": [{"column": "C1", "data_type": "nvarchar"}],
                "column_profile_truncated": True,
            }],
        }
        snapshot = {"catalog": {"table_details": [{"schema_name": "dbo", "table_name": "T"}], "columns": [
            {"schema_name": "dbo", "object_name": "T", "column_name": "C200", "data_type": "nvarchar"},
        ]}, "coverage": {"complete": True}}
        result = live_data_search.search_profiled_data_for_terms(
            Connection(), profile, ["term"], snapshot=snapshot, max_elapsed_seconds=10
        )
    finally:
        live_data_search.execute_select = original

    assert "[C200]" in calls[0]
    assert "[C1]" not in calls[0]
    assert result["complete"] is True


def test_live_search_reports_partial_coverage_when_a_table_query_fails(monkeypatch):
    def fail(*args, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr(live_data_search, "execute_select", fail)
    profile = {
        "table_identity_map": {"T1": {"schema": "dbo", "table": "T"}},
        "tables": [{
            "table_id": "T1", "schema": "dbo", "table": "T",
            "columns": [{"column": "Description", "data_type": "nvarchar"}],
        }],
    }

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["term"], max_elapsed_seconds=10
    )

    assert result["complete"] is False
    assert result["failed_table_count"] == 1
    assert result["matches"] == []


def test_live_search_does_not_run_without_terms(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("SQL must not run without search terms")

    monkeypatch.setattr(live_data_search, "execute_select", unexpected)
    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), {"tables": []}, []
    )
    assert result["status"] == "no_search_terms"
    assert result["raw_values_disclosed"] is False


def test_table_name_match_without_matching_stored_value_is_not_a_result(monkeypatch):
    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        return {"rows": [{"scan_unit_id": "0:0", "m000": None}], "columns": ["m000"]}

    monkeypatch.setattr(live_data_search, "execute_select", fake_execute_select)
    profile = {
        "table_identity_map": {"T1": {"schema": "dbo", "table": "PipeRegister"}},
        "tables": [],
    }
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "dbo", "table_name": "PipeRegister"}],
        "columns": [{
            "schema_name": "dbo",
            "object_name": "PipeRegister",
            "column_name": "Notes",
            "data_type": "nvarchar",
        }],
    }, "coverage": {"complete": True}}

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["pipe"], snapshot=snapshot
    )

    assert result["complete"] is True
    assert result["matches"] == []



def test_wide_table_search_is_split_before_sql_guard_limit(monkeypatch):
    queries = []

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        queries.append((sql, parameters))
        unit_id = re.search(r"N'([0-9]+:[0-9]+)' AS \[scan_unit_id\]", sql).group(1)
        return {
            "rows": [{"scan_unit_id": unit_id}],
            "columns": ["scan_unit_id"],
        }

    monkeypatch.setattr(live_data_search, "execute_select", fake_execute_select)
    columns = [
        {"column": f"LongColumnName_{index:03d}_" + ("X" * 70), "data_type": "nvarchar"}
        for index in range(live_data_search.MAX_COLUMNS_PER_TABLE)
    ]
    table = {
        "table_id": "WIDE",
        "schema": "dbo",
        "table": "WideTable",
        "columns": columns,
    }
    profile = {
        "table_identity_map": {"WIDE": {"schema": "dbo", "table": "WideTable"}},
        "tables": [table],
    }
    catalog = {
        "table_details": [{"schema_name": "dbo", "table_name": "WideTable"}],
        "columns": [
            {
                "schema_name": "dbo",
                "object_name": "WideTable",
                "column_name": column["column"],
                "data_type": column["data_type"],
            }
            for column in columns
        ],
    }

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["term"],
        snapshot={"catalog": catalog, "coverage": {"complete": True}},
        max_elapsed_seconds=10,
    )

    assert result["complete"] is True
    assert result["scanned_table_count"] == 1
    assert result["scanned_query_count"] == len(queries)
    assert len(queries) > 1
    assert all(len(sql) <= live_data_search.MAX_SEARCH_QUERY_LENGTH for sql, _ in queries)
    assert all(parameters == ["term"] for _, parameters in queries)



def test_multiple_tables_are_scanned_in_one_bounded_sql_round_trip(monkeypatch):
    captured = {}

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        captured.update(sql=sql, max_rows=max_rows, parameters=parameters)
        rows = []
        for index in range(max_rows - 1):
            rows.append({
                "scan_unit_id": f"{index}:0",
                "m000": "target" if index == 7 else None,
            })
        return {"rows": rows, "columns": ["scan_unit_id", "m000"]}

    monkeypatch.setattr(live_data_search, "execute_select", fake_execute_select)
    count = 20
    tables = [
        {
            "table_id": f"T{index}",
            "schema": "dbo",
            "table": f"Opaque_{index}",
            "columns": [{"column": "C1", "data_type": "nvarchar"}],
        }
        for index in range(count)
    ]
    profile = {
        "table_identity_map": {
            item["table_id"]: {"schema": item["schema"], "table": item["table"]}
            for item in tables
        },
        "tables": tables,
    }
    snapshot = {
        "catalog": {
            "table_details": [
                {"schema_name": item["schema"], "table_name": item["table"]}
                for item in tables
            ],
            "columns": [
                {
                    "schema_name": item["schema"],
                    "object_name": item["table"],
                    "column_name": "C1",
                    "data_type": "nvarchar",
                }
                for item in tables
            ],
        },
        "coverage": {"complete": True},
    }

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["target"],
        snapshot=snapshot, max_elapsed_seconds=10,
    )

    assert result["complete"] is True
    assert result["scanned_table_count"] == count
    assert result["scanned_query_count"] == 1
    assert captured["max_rows"] == count + 1
    assert captured["parameters"] == ["target"]
    assert all(f"[dbo].[Opaque_{index}]" in captured["sql"] for index in range(count))
    assert result["matches"] == [
        {
            "table_id": "T7",
            "schema": "dbo",
            "table": "Opaque_7",
            "matched_columns": [{"column": "C1", "matched_terms": ["target"]}],
            "matched_terms": ["target"],
            "evidence": "live_sql_text_value_match",
            "table_scan_complete": True,
            "raw_values_disclosed": False,
        }
    ]


def test_batched_search_sql_passes_read_only_ast_validation():
    from app.security import validate_read_only_query

    unit = {
        "unit_id": "0:0",
        "table": {
            "table_id": "T1",
            "schema": "odd]schema",
            "table": "odd'table",
        },
        "columns": [{"column": "value]name", "data_type": "nvarchar"}],
    }
    sql = live_data_search._build_search_batch_query([unit], ["term"])
    safe_sql = validate_read_only_query(sql)

    assert "UNION" not in safe_sql
    assert "[odd'table]" in safe_sql
    assert "N'odd''table' AS [matched_table]" in safe_sql



def test_failed_multi_table_batch_is_split_to_isolate_slow_tables(monkeypatch):
    queries = []

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        unit_ids = re.findall(r"N'([0-9]+:[0-9]+)' AS \[scan_unit_id\]", sql)
        queries.append(unit_ids)
        if len(unit_ids) > 1:
            raise TimeoutError("combined batch exceeded query timeout")
        return {
            "rows": [{"scan_unit_id": unit_ids[0], "m000": None}],
            "columns": ["scan_unit_id", "m000"],
        }

    monkeypatch.setattr(live_data_search, "execute_select", fake_execute_select)
    count = 4
    tables = [
        {
            "table_id": f"T{index}",
            "schema": "dbo",
            "table": f"SlowOrFast_{index}",
            "columns": [{"column": "Description", "data_type": "nvarchar"}],
        }
        for index in range(count)
    ]
    profile = {
        "table_identity_map": {
            item["table_id"]: {"schema": item["schema"], "table": item["table"]}
            for item in tables
        },
        "tables": tables,
    }
    snapshot = {
        "catalog": {
            "table_details": [
                {"schema_name": item["schema"], "table_name": item["table"]}
                for item in tables
            ],
            "columns": [
                {
                    "schema_name": item["schema"],
                    "object_name": item["table"],
                    "column_name": "Description",
                    "data_type": "nvarchar",
                }
                for item in tables
            ],
        },
        "coverage": {"complete": True},
    }

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["term"],
        snapshot=snapshot, max_elapsed_seconds=10,
    )

    assert result["complete"] is True
    assert result["scanned_table_count"] == count
    assert result["partial_table_count"] == 0
    assert result["failed_table_count"] == 0
    assert result["scanned_query_count"] == 7
    assert len(queries) == 7



def test_unknown_catalog_visibility_blocks_definitive_negative_result(monkeypatch):
    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        return {
            "rows": [{"scan_unit_id": "0:0", "m000": None}],
            "columns": ["scan_unit_id", "m000"],
        }

    monkeypatch.setattr(live_data_search, "execute_select", fake_execute_select)
    profile = {
        "table_identity_map": {"T1": {"schema": "dbo", "table": "VisibleTable"}},
        "tables": [],
    }
    snapshot = {
        "catalog": {
            "table_details": [{"schema_name": "dbo", "table_name": "VisibleTable"}],
            "columns": [{
                "schema_name": "dbo",
                "object_name": "VisibleTable",
                "column_name": "Description",
                "data_type": "nvarchar",
            }],
        },
        "coverage": {"complete": False},
    }

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["term"],
        snapshot=snapshot, max_elapsed_seconds=10,
    )

    assert result["scanned_table_count"] == 1
    assert result["matches"] == []
    assert result["catalog_coverage_complete"] is False
    assert result["complete"] is False


def test_empty_database_catalog_can_be_complete_with_confirmed_visibility(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("No table query should run for an empty catalog")

    monkeypatch.setattr(live_data_search, "execute_select", unexpected)
    snapshot = {
        "catalog": {"table_details": [], "columns": []},
        "coverage": {"complete": True},
    }

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), {"tables": []}, ["term"],
        snapshot=snapshot, max_elapsed_seconds=10,
    )

    assert result["eligible_table_count"] == 0
    assert result["scanned_table_count"] == 0
    assert result["catalog_table_metadata_available"] is True
    assert result["catalog_column_metadata_available"] is True
    assert result["complete"] is True



def test_live_search_includes_profiled_sql_server_views(monkeypatch):
    captured = {}

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        captured["sql"] = sql
        return {
            "rows": [{"scan_unit_id": "0:0", "m000": "target"}],
            "columns": ["scan_unit_id", "m000"],
        }

    monkeypatch.setattr(live_data_search, "execute_select", fake_execute_select)
    profile = {
        "table_identity_map": {},
        "view_identity_map": {"V00001": {"schema": "reporting", "table": "v_data"}},
        "tables": [],
        "view_profiles": [{
            "table_id": "V00001", "schema": "reporting", "table": "v_data",
            "columns": [{"column": "Description", "data_type": "nvarchar"}],
        }],
    }
    snapshot = {
        "catalog": {
            "table_details": [],
            "view_details": [{"schema_name": "reporting", "table_name": "v_data"}],
            "columns": [{
                "schema_name": "reporting", "object_name": "v_data",
                "column_name": "Description", "data_type": "nvarchar",
            }],
        },
        "coverage": {"complete": True},
    }

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["target"], snapshot=snapshot,
    )

    assert "[reporting].[v_data]" in captured["sql"]
    assert result["matched_table_count"] == 1
    assert result["complete"] is True
