from app.sqlserver.introspection import CATALOG_QUERIES, inspect_database


class FakeCursor:
    def __init__(self):
        self.current_query = ""
        self.description = []
        self.closed = False

    def execute(self, query):
        self.current_query = query
        assert query.lstrip().upper().startswith("SELECT")
        if "sys.sequences" in query:
            raise RuntimeError("catalog not available: unsupported catalog column")
        if "FROM sys.change_tracking_tables ct" in query:
            self.description = [
                ("schema_name",), ("table_name",), ("object_id",),
                ("is_track_columns_updated_on",), ("min_valid_version",),
            ]
        elif "FROM sys.sql_modules m" in query:
            self.description = [
                ("schema_name",), ("name",), ("type_desc",), ("definition",),
                ("uses_ansi_nulls",), ("uses_quoted_identifier",), ("is_schema_bound",),
            ]
        elif "JOIN sys.columns c ON c.object_id=o.object_id" in query:
            self.description = [
                ("schema_name",), ("object_name",), ("column_id",),
                ("column_name",), ("type_schema",), ("data_type",),
                ("max_length",), ("precision",), ("scale",), ("is_nullable",),
                ("is_identity",), ("is_computed",),
            ]
        elif "GROUP BY s.name,o.type" in query:
            self.description = [("schema_name",), ("type",), ("object_count",)]
        elif "FROM sys.objects o JOIN sys.schemas s" in query:
            self.description = [
                ("schema_name",), ("name",), ("type",), ("type_desc",),
                ("create_date",), ("modify_date",), ("is_ms_shipped",),
            ]
        else:
            self.description = [("value",)]

    def fetchall(self):
        if "FROM sys.change_tracking_tables ct" in self.current_query:
            return [("dbo", "Orders", 42, False, 7)]
        if "FROM sys.sql_modules m" in self.current_query:
            return [(
                "reporting", "vw_secret", "VIEW",
                "CREATE VIEW reporting.vw_secret AS SELECT CASE WHEN flag = 'PRIVATE' THEN amount * 100 ELSE 0 END AS metric FROM dbo.T",
                True, True, False,
            )]
        if "JOIN sys.columns c ON c.object_id=o.object_id" in self.current_query:
            return [("visible", "object", 1, "id", "sys", "int",
                     4, 10, 0, False, False, False)]
        if "GROUP BY s.name,o.type" in self.current_query:
            return [("visible", "visible", 1)]
        if "FROM sys.objects o JOIN sys.schemas s" in self.current_query:
            return [("visible", "object", "visible", "OBJECT", None, None, False)]
        return [("visible",)]

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()

    def cursor(self):
        return self.fake_cursor


def test_catalog_scan_uses_select_only_and_reports_unavailable_areas():
    connection = FakeConnection()
    result = inspect_database(connection)
    assert "sequences" not in result["catalog"]
    assert result["unavailable"] == [{
        "area": "sequences",
        "error": "RuntimeError",
        "message": "catalog not available: unsupported catalog column",
    }]
    assert len(result["catalog"]) == len(CATALOG_QUERIES) - 1
    columns_query = CATALOG_QUERIES["columns"]
    assert "FROM sys.objects o" in columns_query
    assert "o.type IN" not in columns_query
    assert "o.is_ms_shipped=0" in columns_query
    assert "sys.columns" in columns_query
    assert "ORDER BY" not in columns_query
    assert "CONVERT(nvarchar(100),current_value)" in CATALOG_QUERIES["sequences"]
    assert "CONVERT(nvarchar(max),value)" in CATALOG_QUERIES["extended_properties"]
    assert "module_analysis" in result
    assert "coverage" in result
    assert "server_info" in CATALOG_QUERIES
    assert "sys.dm_exec_describe_first_result_set_for_object" in CATALOG_QUERIES["procedure_result_columns"]
    assert "sys.parameters" in CATALOG_QUERIES["function_signatures"]
    assert "metadata_permissions" in CATALOG_QUERIES
    assert result["catalog"]["change_tracking_tables"] == [{
        "schema_name": "dbo",
        "table_name": "Orders",
        "object_id": 42,
        "is_track_columns_updated_on": False,
        "min_valid_version": 7,
    }]
    assert "CHANGE_TRACKING_MIN_VALID_VERSION" in CATALOG_QUERIES["change_tracking_tables"]
    assert "GROUP BY s.name,o.type" in CATALOG_QUERIES["catalog_object_counts"]
    assert result["catalog_reconciliation"]["status"] == "matched"
    assert result["coverage"]["counts"]["catalog_object_count"] == 1
    assert "server_version_unknown" in {
        item["code"] for item in result["coverage"]["limitations"]
    }
    assert result["module_analysis"]["summary"]["module_count"] == 1
    assert result["module_analysis"]["summary"]["parsed_module_count"] == 1
    assert result["catalog"]["modules"][0]["definition"] is None
    assert result["catalog"]["modules"][0]["definition_status"] == "analyzed_and_redacted"
    projection = result["module_analysis"]["modules"][0]["projections"][0]["expression"]
    assert "PRIVATE" not in projection
    assert "[REDACTED_STRING_LITERAL]" in projection
    assert "* 100" in projection
    assert connection.fake_cursor.closed is True


def test_catalog_summary_counts_views_and_procedures_from_type_breakdown():
    from app.sqlserver.introspection import _catalog_summary

    summary = _catalog_summary(
        objects=[
            {"type": "V ", "type_desc": "VIEW"},
            {"type": "V ", "type_desc": "VIEW"},
            {"type": "P ", "type_desc": "SQL_STORED_PROCEDURE"},
            {"type": "P ", "type_desc": "SQL_STORED_PROCEDURE"},
            {"type": "P ", "type_desc": "SQL_STORED_PROCEDURE"},
            {"type": "U ", "type_desc": "USER_TABLE"},
        ],
        table_details=[{"table_name": "T1"}],
    )
    assert summary["view_count"] == 2
    assert summary["procedure_count"] == 3
    assert summary["user_table_count"] == 1



def test_sql_constraint_expression_redacts_string_literals_and_preserves_numbers():
    from app.sqlserver.introspection import _redact_sql_expression

    expression = _redact_sql_expression("([Status] = N'PRIVATE-TOKEN' AND [Amount] > 100)")
    assert "PRIVATE-TOKEN" not in expression
    assert "[REDACTED_STRING_LITERAL]" in expression
    assert "100" in expression


def test_unparseable_sql_constraint_expression_is_not_persisted():
    from app.sqlserver.introspection import _redact_sql_expression

    expression = _redact_sql_expression("([Status] = N'PRIVATE-TOKEN")
    assert expression == "[REDACTED_UNPARSEABLE_SQL_EXPRESSION]"
    assert "PRIVATE-TOKEN" not in expression
