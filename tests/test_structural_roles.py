from app.analysis.structural_roles import discover_structural_roles


def test_structural_roles_detect_history_reference_junction_and_detail_hypotheses():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "dbo", "table": "invoice_header"},
            "T2": {"schema": "dbo", "table": "invoice_line"},
            "T3": {"schema": "dbo", "table": "product_tag"},
            "T4": {"schema": "dbo", "table": "order_status"},
            "T5": {"schema": "dbo", "table": "audit_event_log"},
            "T6": {"schema": "dbo", "table": "product"},
            "T7": {"schema": "dbo", "table": "tag"},
        },
        "tables": [
            {"table_id": "T1", "columns": [
                {"column": "invoice_number", "semantic_roles": ["document"]},
                {"column": "invoice_date", "semantic_roles": ["date"]},
            ]},
            {"table_id": "T2", "columns": [
                {"column": "invoice_id", "semantic_roles": ["document"]},
                {"column": "product_id", "semantic_roles": ["product"]},
                {"column": "quantity", "semantic_roles": ["quantity"]},
                {"column": "line_amount", "semantic_roles": ["amount"]},
            ]},
            {"table_id": "T3", "columns": [
                {"column": "product_id", "semantic_roles": ["product"]},
                {"column": "tag_id", "semantic_roles": []},
                {"column": "created_at", "semantic_roles": ["date"]},
            ]},
            {"table_id": "T4", "columns": [
                {"column": "status_code", "semantic_roles": ["status"]},
                {"column": "status_title", "semantic_roles": []},
            ]},
            {"table_id": "T5", "columns": [
                {"column": "event_date", "semantic_roles": ["date"]},
                {"column": "event_status", "semantic_roles": ["status"]},
            ]},
            {"table_id": "T6", "columns": [
                {"column": "product_id", "semantic_roles": ["product"]},
            ]},
            {"table_id": "T7", "columns": [
                {"column": "tag_id", "semantic_roles": []},
            ]},
        ],
    }
    snapshot = {"catalog": {"foreign_keys": [
        {"parent_schema": "dbo", "parent_table": "invoice_line",
         "parent_column": "invoice_id", "referenced_schema": "dbo",
         "referenced_table": "invoice_header", "referenced_column": "id"},
        {"parent_schema": "dbo", "parent_table": "product_tag",
         "parent_column": "product_id", "referenced_schema": "dbo",
         "referenced_table": "product", "referenced_column": "id"},
        {"parent_schema": "dbo", "parent_table": "product_tag",
         "parent_column": "tag_id", "referenced_schema": "dbo",
         "referenced_table": "tag", "referenced_column": "id"},
    ]}}

    result = discover_structural_roles(profile, snapshot)
    by_table = {}
    for item in result["hypotheses"]:
        by_table.setdefault(item["table"], set()).add(item["role"])

    assert "detail" in by_table["invoice_line"]
    assert "junction" in by_table["product_tag"]
    assert "reference" in by_table["order_status"]
    assert "history_or_audit" in by_table["audit_event_log"]
    assert result["validated_count"] == 0
    assert all(item["validated"] is False for item in result["hypotheses"])


def test_structural_role_filter_keeps_fk_context_but_limits_returned_candidates():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "dbo", "table": "invoice_header"},
            "T2": {"schema": "dbo", "table": "invoice_line"},
        },
        "tables": [
            {"table_id": "T1", "columns": [
                {"column": "invoice_number", "semantic_roles": ["document"]},
                {"column": "invoice_date", "semantic_roles": ["date"]},
            ]},
            {"table_id": "T2", "columns": [
                {"column": "product_id", "semantic_roles": ["product"]},
                {"column": "quantity", "semantic_roles": ["quantity"]},
            ]},
        ],
    }
    snapshot = {"catalog": {"foreign_keys": [{
        "parent_schema": "dbo", "parent_table": "invoice_line",
        "parent_column": "invoice_id", "referenced_schema": "dbo",
        "referenced_table": "invoice_header", "referenced_column": "id",
    }]}}

    result = discover_structural_roles(profile, snapshot, candidate_ids={"T2"})

    assert [item["table_id"] for item in result["hypotheses"]] == ["T2"]
    assert result["hypotheses"][0]["role"] == "detail"
