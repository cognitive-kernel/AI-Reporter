from app.analysis import live_data_search


class FakeCursorConnection:
    timeout = 0


def test_live_search_uses_parameterized_terms_and_returns_only_column_evidence(monkeypatch):
    captured = {}

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        captured.update(sql=sql, parameters=parameters, max_rows=max_rows, timeout=timeout)
        return {
            "rows": [{"m000": "لوله", "m001": "pipe"}],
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
        ]}},
    )

    assert "CHARINDEX(search_terms.[term], " in captured["sql"]
    assert "CROSS JOIN (VALUES (?), (?))" in captured["sql"]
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
        return {"rows": [{"m000": "term"}], "columns": ["m000"]}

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
        ]}}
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
        return {"rows": [{"m000": None}], "columns": ["m000"]}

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
    }}

    result = live_data_search.search_profiled_data_for_terms(
        FakeCursorConnection(), profile, ["pipe"], snapshot=snapshot
    )

    assert result["complete"] is True
    assert result["matches"] == []



def test_wide_table_search_is_split_before_sql_guard_limit(monkeypatch):
    queries = []

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        queries.append((sql, parameters))
        return {"rows": [{}], "columns": []}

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
        FakeCursorConnection(), profile, ["term"], snapshot={"catalog": catalog},
        max_elapsed_seconds=10,
    )

    assert result["complete"] is True
    assert result["scanned_table_count"] == 1
    assert result["scanned_query_count"] == len(queries)
    assert len(queries) > 1
    assert all(len(sql) <= live_data_search.MAX_SEARCH_QUERY_LENGTH for sql, _ in queries)
    assert all(parameters == ["term"] for _, parameters in queries)
