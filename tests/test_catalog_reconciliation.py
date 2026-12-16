from app.analysis.catalog_reconciliation import reconcile_catalog_object_counts


def test_catalog_reconciliation_matches_schema_and_type_counts():
    objects = [
        {"schema_name": "dbo", "type": "U"},
        {"schema_name": "dbo", "type": "U"},
        {"schema_name": "sales", "type": "V"},
    ]
    reference = [
        {"schema_name": "dbo", "type": "U", "object_count": 2},
        {"schema_name": "sales", "type": "V", "object_count": 1},
    ]

    result = reconcile_catalog_object_counts(objects, reference)

    assert result["status"] == "matched"
    assert result["scanned_object_count"] == 3
    assert result["catalog_object_count"] == 3
    assert result["mismatch_group_count"] == 0


def test_catalog_reconciliation_reports_missing_and_extra_objects():
    objects = [
        {"schema_name": "dbo", "type": "U"},
        {"schema_name": "dbo", "type": "P"},
    ]
    reference = [
        {"schema_name": "dbo", "type": "U", "object_count": 2},
        {"schema_name": "sales", "type": "V", "object_count": 1},
    ]

    result = reconcile_catalog_object_counts(objects, reference)

    assert result["status"] == "mismatch"
    assert result["scanned_object_count"] == 2
    assert result["catalog_object_count"] == 3
    assert result["mismatch_group_count"] == 3
    assert {item["type"] for item in result["differences"]} == {"U", "P", "V"}
