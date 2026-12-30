from app.analysis.semantic_context import build_contextual_inference_batches


def _table(table_id, columns=2):
    return {
        "table_id": table_id,
        "column_count": columns,
        "sampled_rows": 20,
        "columns": [
            {
                "column": f"c{index}",
                "data_type": "int",
                "sample_null_ratio": 0.0,
                "sample_distinct_ratio": 0.8,
                "sample_value_kinds": {"numeric": 20},
            }
            for index in range(columns)
        ],
    }


def test_graph_batches_keep_cross_chunk_relationship_context():
    tables = [_table(f"T{i:05d}") for i in range(1, 10)]
    relationships = [
        {
            "from_table_id": f"T{i:05d}",
            "to_table_id": f"T{i + 1:05d}",
            "evidence_type": "sampled_value_overlap",
            "verified": False,
            "confidence": "medium",
        }
        for i in range(1, 9)
    ]

    units = build_contextual_inference_batches(tables, relationships, max_tables=3)

    assert len(units) == 3
    for _key, primary, context in units:
        primary_ids = {item["table_id"] for item in primary}
        assert len(primary_ids) <= 3
        assert context["component_table_count"] == 9
        assert context["relationships"]
        assert all(
            edge["from_table_id"] in {item["table_id"] for item in tables}
            and edge["to_table_id"] in {item["table_id"] for item in tables}
            for edge in context["relationships"]
        )
    assert any(context["related_tables"] for _key, _primary, context in units)


def test_disconnected_catalog_uses_stable_legacy_batches():
    tables = [_table(f"T{i:05d}") for i in range(1, 14)]
    units = build_contextual_inference_batches(tables, [])

    assert [len(batch) for _key, batch, _context in units] == [6, 6, 1]
    assert all(not context["relationships"] for _key, _batch, context in units)


def test_context_does_not_expose_sampled_values_or_catalog_identifiers():
    tables = [_table("T00001"), _table("T00002")]
    edges = [{
        "from_table_id": "T00001",
        "to_table_id": "T00002",
        "evidence_type": "sampled_value_overlap",
        "verified": False,
        "confidence": "low",
    }]
    _key, _primary, context = build_contextual_inference_batches(tables, edges)[0]
    rendered = repr(context)
    assert "secret" not in rendered.casefold()
    assert "101" not in rendered
    assert "secretaliastype" not in rendered.casefold()


def test_graph_batches_can_be_sized_for_cpu_local_inference():
    tables = [_table(f"T{i:05d}") for i in range(1, 5)]
    relationships = [
        {"from_table_id": "T00001", "to_table_id": "T00002", "evidence_type": "validated_data_relationship", "verified": True, "confidence": "high"},
        {"from_table_id": "T00002", "to_table_id": "T00003", "evidence_type": "validated_data_relationship", "verified": True, "confidence": "high"},
        {"from_table_id": "T00003", "to_table_id": "T00004", "evidence_type": "validated_data_relationship", "verified": True, "confidence": "high"},
    ]
    units = build_contextual_inference_batches(tables, relationships, max_tables=2, max_context_tables=8)
    assert len(units) == 2
    assert all(len(primary) <= 2 for _key, primary, _context in units)
    assert all(context["relationships"] for _key, _primary, context in units)
    assert all(context["related_tables"] for _key, _primary, context in units)
