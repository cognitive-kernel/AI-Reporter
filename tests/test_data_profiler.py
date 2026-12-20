from app.analysis.data_profiler import DataProfiler


def test_profiler_does_not_assign_roles_from_column_names():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "sales", "table_name": "invoice_line"}],
        "columns": [
            {"schema_name": "sales", "object_name": "invoice_line",
             "column_name": "DiscountAmount", "data_type": "decimal"},
            {"schema_name": "sales", "object_name": "invoice_line",
             "column_name": "TaxAmount", "data_type": "decimal"},
        ],
        "foreign_keys": [],
    }}
    result = DataProfiler().profile(connection, snapshot)
    roles = {item["column"]: item["semantic_roles"]
             for item in result["tables"][0]["columns"]}

    assert roles == {"DiscountAmount": [], "TaxAmount": []}
