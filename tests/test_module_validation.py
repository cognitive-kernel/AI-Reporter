from app.sqlserver.module_validation import validate_view_definitions


class FakeCursor:
    def __init__(self):
        self.statements = []
        self.closed = False

    def execute(self, sql):
        self.statements.append(sql)
        if "BrokenView" in sql:
            raise RuntimeError("binding failed")

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.timeout = 17
        self.fake_cursor = FakeCursor()

    def cursor(self):
        return self.fake_cursor


def test_live_view_validation_compiles_only_visible_parsed_views_without_fetching_rows():
    connection = FakeConnection()
    snapshot = {
        "module_analysis": {
            "modules": [
                {"schema": "dbo", "name": "GoodView", "type_desc": "VIEW",
                 "definition_status": "visible", "parse_status": "parsed"},
                {"schema": "dbo", "name": "BrokenView", "type_desc": "VIEW",
                 "definition_status": "visible", "parse_status": "parsed"},
                {"schema": "dbo", "name": "HiddenView", "type_desc": "VIEW",
                 "definition_status": "hidden_or_empty", "parse_status": "not_attempted"},
                {"schema": "dbo", "name": "Proc", "type_desc": "SQL_STORED_PROCEDURE",
                 "definition_status": "visible", "parse_status": "parsed"},
            ],
        },
    }

    result = validate_view_definitions(connection, snapshot, timeout=4)

    assert result["checked_count"] == 2
    assert result["validated_count"] == 1
    assert result["failed_count"] == 1
    assert result["results"][0]["status"] == "validated"
    assert result["results"][1]["error_type"] == "RuntimeError"
    assert connection.fake_cursor.statements == [
        "SELECT TOP (0) * FROM [dbo].[GoodView]",
        "SELECT TOP (0) * FROM [dbo].[BrokenView]",
    ]
    assert connection.fake_cursor.closed is True
    assert connection.timeout == 17
    assert result["raw_values_disclosed"] is False


def test_live_view_validation_escapes_bracket_identifiers():
    connection = FakeConnection()
    snapshot = {
        "module_analysis": {
            "modules": [{
                "schema": "reporting]area", "name": "View]Name", "type_desc": "VIEW",
                "definition_status": "visible", "parse_status": "parsed",
            }],
        },
    }

    result = validate_view_definitions(connection, snapshot)

    assert result["validated_count"] == 1
    assert connection.fake_cursor.statements == [
        "SELECT TOP (0) * FROM [reporting]]area].[View]]Name]",
    ]


def test_live_view_validation_respects_candidate_limit():
    connection = FakeConnection()
    modules = [{
        "schema": "dbo", "name": f"View{i}", "type_desc": "VIEW",
        "definition_status": "visible", "parse_status": "parsed",
    } for i in range(5)]

    result = validate_view_definitions(
        connection, {"module_analysis": {"modules": modules}}, max_views=2
    )

    assert result["checked_count"] == 2
