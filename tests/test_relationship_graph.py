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


def test_graph_does_not_promote_legacy_sample_join_to_full_verification():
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
    assert edge["evidence_type"] == "probable_sample_value_overlap"
    assert edge["verified"] is False


def test_graph_includes_static_sql_join_as_unverified_structural_evidence():
    snapshot = {"catalog": {}}
    identities = {
        ("dbo", "opaque_header"): "T_HEADER",
        ("dbo", "opaque_line"): "T_LINE",
    }
    module_analysis = {"modules": [{
        "schema": "dbo",
        "name": "vw_opaque",
        "parse_status": "parsed",
        "join_evidence": [{
            "select_id": "select:1",
            "join_type": "INNER",
            "equality_pairs": [{
                "left": {
                    "source_schema": "dbo", "source_name": "opaque_header",
                    "source_database": "", "column": "A1",
                },
                "right": {
                    "source_schema": "dbo", "source_name": "opaque_line",
                    "source_database": "", "column": "B7",
                },
            }],
        }],
    }]}

    result = build_relationship_evidence(
        snapshot, identities, {"T_HEADER", "T_LINE"},
        module_analysis=module_analysis,
    )

    assert len(result["direct_relationships"]) == 1
    edge = result["direct_relationships"][0]
    assert edge["evidence_type"] == "static_sql_join"
    assert edge["verified"] is False
    assert edge["validation_status"] == "static_sql_join_not_live_validated"
    assert edge["from_table"]["column"] == "A1"
    assert edge["to_table"]["column"] == "B7"


def test_graph_excludes_cross_database_static_sql_join_until_identity_is_resolved():
    result = build_relationship_evidence(
        {"catalog": {}},
        {("dbo", "header"): "A", ("dbo", "line"): "B"},
        {"A", "B"},
        module_analysis={"modules": [{
            "parse_status": "parsed",
            "join_evidence": [{"equality_pairs": [{
                "left": {
                    "source_schema": "dbo", "source_name": "header",
                    "source_database": "ExternalDb", "column": "Id",
                },
                "right": {
                    "source_schema": "dbo", "source_name": "line",
                    "source_database": "", "column": "HeaderId",
                },
            }]}],
        }]},
    )

    assert result["direct_relationships"] == []
