from app.analysis.document_lifecycle import discover_document_lifecycle


def test_lifecycle_candidate_requires_document_and_status_roles():
    profile = {
        "tables": [
            {
                "table_id": "T1",
                "schema": "sales",
                "table": "SalesDocument",
                "columns": [
                    {"column": "DocumentId", "semantic_roles": ["document"]},
                    {"column": "DocumentStatus", "semantic_roles": ["status"]},
                    {"column": "CreatedDate", "semantic_roles": ["date"]},
                ],
            },
            {
                "table_id": "T2",
                "schema": "sales",
                "table": "Customer",
                "columns": [
                    {"column": "CustomerStatus", "semantic_roles": ["status"]},
                ],
            },
        ],
        "table_identity_map": {},
    }
    result = discover_document_lifecycle(profile)

    assert result["candidate_count"] == 1
    candidate = result["candidates"][0]
    assert candidate["table"] == "SalesDocument"
    assert candidate["validated"] is False
    assert "read_only_distinct_status_values" in candidate["required_validation"]


def test_lifecycle_reports_fk_neighbors_without_claiming_transitions():
    profile = {
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "PurchaseOrder",
            "columns": [
                {"column": "OrderId", "semantic_roles": ["document"]},
                {"column": "Status", "semantic_roles": ["status"]},
            ],
        }],
        "table_identity_map": {},
    }
    snapshot = {"catalog": {"foreign_keys": [{
        "parent_schema": "dbo",
        "parent_table": "PurchaseOrder",
        "referenced_schema": "dbo",
        "referenced_table": "Supplier",
        "foreign_key_name": "FK_Order_Supplier",
    }]}}
    result = discover_document_lifecycle(profile, snapshot)

    candidate = result["candidates"][0]
    assert candidate["foreign_key_neighbors"][0]["table"] == "Supplier"
    assert candidate["validated"] is False
    assert result["validated_transition_count"] == 0


def test_empty_or_incomplete_metadata_produces_no_lifecycle_claims():
    assert discover_document_lifecycle({})["candidates"] == []
    result = discover_document_lifecycle({
        "tables": [{
            "schema": "dbo",
            "table": "Something",
            "columns": [{"column": "State", "semantic_roles": ["status"]}],
        }]
    })
    assert result["candidate_count"] == 0


def test_lifecycle_exposes_allowlisted_sampled_status_semantics_as_unverified():
    profile = {
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "SalesDocument",
            "columns": [
                {"column": "DocumentId", "semantic_roles": ["document"]},
                {
                    "column": "Status",
                    "semantic_roles": ["status"],
                    "sample_value_semantics": {
                        "concepts": ["status"],
                        "matched_terms": {"status": ["approved", "draft"]},
                        "matched_sample_count": 4,
                    },
                },
            ],
        }],
        "table_identity_map": {},
    }

    candidate = discover_document_lifecycle(profile)["candidates"][0]

    assert candidate["observed_status_semantics"] == [{
        "column": "Status",
        "recognized_concepts": ["status"],
        "matched_terms": {"status": ["approved", "draft"]},
        "matched_sample_count": 4,
        "evidence_scope": "bounded_sample_allowlisted_tokens",
        "validated": False,
    }]
    assert candidate["validated"] is False
    assert "read_only_distinct_status_values" in candidate["required_validation"]
