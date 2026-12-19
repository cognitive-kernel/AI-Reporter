from app.analysis.relationship_graph import build_relationship_evidence


def test_graph_builds_mixed_paths_from_foreign_keys_and_opaque_sample_links():
    snapshot = {"catalog": {"foreign_keys": [{
        "parent_schema": "s", "parent_table": "detail",
        "referenced_schema": "s", "referenced_table": "header",
        "foreign_key_name": "FK_detail_header",
    }]}}
    identities = {
        ("s", "detail"): "T_DETAIL",
        ("s", "header"): "T_HEADER",
    }
    links = {"relationships": [{
        "from_table_id": "T_DETAIL",
        "to_table_id": "T_LOOKUP",
        "from_table": {"schema": "s", "table": "detail", "column": "A1"},
        "to_table": {"schema": "s", "table": "lookup", "column": "B7"},
        "evidence_type": "sampled_value_overlap",
        "shared_distinct_value_count": 8,
        "confidence": "medium",
        "verified": False,
    }]}

    result = build_relationship_evidence(
        snapshot, identities, {"T_HEADER", "T_LOOKUP"},
        data_relationships=links,
    )

    assert len(result["direct_relationships"]) == 2
    path = result["indirect_paths"][0]
    assert path["table_ids"] == ["T_HEADER", "T_DETAIL", "T_LOOKUP"]
    assert path["evidence_type"] == "mixed_relationship_path"
    assert path["evidence_types"] == [
        "declared_fk", "probable_sample_value_overlap"
    ]
    assert path["all_edges_verified"] is False
    inferred = next(
        edge for edge in result["direct_relationships"]
        if edge.get("evidence_type") == "probable_sample_value_overlap"
    )
    assert inferred["verified"] is False
    assert inferred["validation_status"] == "not_validated"


def test_graph_preserves_validated_data_join_status():
    result = build_relationship_evidence(
        {"catalog": {}}, {}, {"A", "B"},
        data_relationships={"relationships": [{
            "from_table_id": "A", "to_table_id": "B",
            "verified": True,
            "validation_status": "validated_read_only_join",
            "confidence": "high",
        }]},
    )

    edge = result["direct_relationships"][0]
    assert edge["evidence_type"] == "validated_read_only_join"
    assert edge["verified"] is True
