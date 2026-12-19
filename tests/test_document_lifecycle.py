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



def test_discovers_opaque_state_column_from_low_cardinality_shape_and_relationship():
    profile = {
        "tables": [{
            "table_id": "T009",
            "schema": "s",
            "table": "X91",
            "relationship_count": 0,
            "columns": [
                {
                    "column": "A1",
                    "data_type": "bigint",
                    "semantic_roles": [],
                    "sample_non_null_count": 8,
                    "sample_distinct_count": 8,
                    "sample_distinct_ratio": 1.0,
                },
                {
                    "column": "B7",
                    "data_type": "datetime2",
                    "semantic_roles": ["date"],
                },
                {
                    "column": "C4",
                    "data_type": "nvarchar",
                    "semantic_roles": [],
                    "sample_non_null_count": 8,
                    "sample_distinct_count": 2,
                    "sample_distinct_ratio": 0.25,
                },
                {
                    "column": "D3",
                    "data_type": "decimal",
                    "semantic_roles": [],
                },
            ],
        }],
        "data_relationships": {
            "relationships": [{
                "from_table_id": "T009",
                "to_table_id": "T010",
                "evidence_type": "sampled_value_overlap",
                "verified": False,
            }]
        },
    }

    result = discover_document_lifecycle(profile)
    assert result["candidate_count"] == 1
    candidate = result["candidates"][0]
    assert candidate["table"] == "X91"
    assert candidate["candidate_role"] == "opaque_process_lifecycle_candidate"
    assert candidate["status_columns"] == []
    assert candidate["categorical_state_candidate_columns"] == ["C4"]
    assert candidate["validated"] is False
    assert "low_cardinality_categorical_column_shape" in candidate["evidence"]
    assert result["validated_transition_count"] == 0


def test_does_not_promote_high_cardinality_or_sensitive_fields_to_state_candidates():
    profile = {
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "Opaque",
            "columns": [
                {"column": "A", "data_type": "bigint", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 8,
                 "sample_distinct_ratio": 1.0},
                {"column": "B", "data_type": "datetime2", "semantic_roles": ["date"]},
                {"column": "C", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 7,
                 "sample_distinct_ratio": 0.875},
                {"column": "Phone", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 2,
                 "sample_distinct_ratio": 0.25},
            ],
        }],
        "data_relationships": {
            "relationships": [{"from_table_id": "T1", "to_table_id": "T2"}]
        },
    }

    result = discover_document_lifecycle(profile)

    assert result["candidate_count"] == 0
    assert result["validated_transition_count"] == 0


def test_lifecycle_candidate_count_is_bounded_and_reports_truncation():
    profile = {
        "tables": [{
            "table_id": f"T{index}",
            "schema": "dbo",
            "table": f"Opaque{index}",
            "columns": [
                {"column": "A", "data_type": "bigint", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 8,
                 "sample_distinct_ratio": 1.0},
                {"column": "B", "data_type": "datetime2", "semantic_roles": ["date"]},
                {"column": "C", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 2,
                 "sample_distinct_ratio": 0.25},
            ],
            "relationship_count": 1,
        } for index in range(120)],
    }

    result = discover_document_lifecycle(profile)

    assert result["candidate_count"] == 100
    assert result["truncated"] is True
    assert result["validated_transition_count"] == 0
