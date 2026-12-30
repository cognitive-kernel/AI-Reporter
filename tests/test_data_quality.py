from app.analysis.data_quality import analyze_profile_quality


def test_reports_sampled_quality_signals_without_claiming_invalid_data():
    profile = {
        "tables": [{
            "table_id": "T1", "schema": "s", "table": "t",
            "sampled_rows": 20,
            "columns": [
                {
                    "column": "mostly_null", "data_type": "int",
                    "sample_non_null_count": 8, "sample_null_ratio": 0.6,
                    "sample_distinct_count": 5, "sample_distinct_ratio": 0.625,
                    "sample_value_kinds": {"numeric": 8},
                },
                {
                    "column": "empty_text", "data_type": "nvarchar",
                    "sample_non_null_count": 20, "sample_null_ratio": 0,
                    "sample_distinct_count": 3, "sample_distinct_ratio": 0.15,
                    "sample_value_kinds": {"empty": 3, "text": 12, "numeric_like": 5},
                },
                {
                    "column": "candidate_id", "data_type": "bigint",
                    "sample_non_null_count": 20, "sample_null_ratio": 0,
                    "sample_distinct_count": 20, "sample_distinct_ratio": 1,
                    "sample_value_kinds": {"numeric": 20},
                },
            ],
        }],
    }

    result = analyze_profile_quality(profile)
    columns = {item["column"]: item for item in result["tables"][0]["columns"]}

    assert columns["mostly_null"]["signals"][0]["code"] == "high_null_ratio"
    assert {item["code"] for item in columns["empty_text"]["signals"]} == {
        "empty_text_values", "mixed_text_formats",
    }
    assert columns["candidate_id"]["signals"][0]["code"] == "candidate_key"
    assert result["summary"]["high_severity_signals"] == 1
    assert result["summary"]["candidate_key_columns"] == 1
    assert result["raw_values_disclosed"] is False
    assert "not proof of invalid data" in result["interpretation"]


def test_uses_deep_profile_metrics_when_available():
    profile = {
        "tables": [{
            "table_id": "T2", "schema": "s", "table": "wide",
            "sampled_rows": 8, "deep_sampled_rows": 32,
            "columns": [{
                "column": "status", "data_type": "nvarchar",
                "sample_non_null_count": 8, "sample_null_ratio": 0,
                "sample_distinct_count": 8, "sample_distinct_ratio": 1,
                "sample_value_kinds": {"text": 8},
                "deep_sample_non_null_count": 32,
                "deep_sample_null_ratio": 0.75,
                "deep_sample_distinct_count": 2,
                "deep_sample_distinct_ratio": 0.25,
                "deep_sample_value_kinds": {"text": 8},
            }],
        }],
    }

    result = analyze_profile_quality(profile)
    column = result["tables"][0]["columns"][0]

    assert column["sample_source"] == "deep"
    assert column["sample_size"] == 32
    assert column["null_ratio"] == 0.75
    assert column["signals"][0]["code"] == "high_null_ratio"


def test_does_not_infer_quality_from_too_small_or_empty_samples():
    profile = {
        "tables": [{
            "table_id": "T3", "schema": "s", "table": "small",
            "sampled_rows": 3,
            "columns": [{
                "column": "value", "data_type": "nvarchar",
                "sample_non_null_count": 3, "sample_null_ratio": 0,
                "sample_distinct_count": 1, "sample_distinct_ratio": 1 / 3,
                "sample_value_kinds": {"text": 3},
            }],
        }],
    }

    result = analyze_profile_quality(profile)

    assert result["summary"]["signals"] == 0
    assert result["summary"]["insufficient_sample_columns"] == 1
    assert result["summary"]["assessed_columns"] == 0
    assert result["status"] == "partially_assessed"
    assert result["tables"][0]["columns"][0]["assessment_status"] == "insufficient_sample"
    assert result["tables"][0]["columns"][0]["signals"] == []



def test_distinguishes_assessed_clean_sample_from_insufficient_sample():
    profile = {
        "tables": [{
            "table_id": "T4", "schema": "lab", "table": "mixed",
            "sampled_rows": 12,
            "columns": [
                {
                    "column": "observed", "data_type": "int",
                    "sample_non_null_count": 12, "sample_null_ratio": 0,
                    "sample_distinct_count": 5, "sample_distinct_ratio": 5 / 12,
                    "sample_value_kinds": {"numeric": 12},
                },
            ],
        }, {
            "table_id": "T5", "schema": "lab", "table": "empty_sample",
            "sampled_rows": 0,
            "columns": [{
                "column": "not_sampled", "data_type": "nvarchar",
                "sample_non_null_count": 0, "sample_null_ratio": None,
                "sample_distinct_count": 0, "sample_distinct_ratio": None,
                "sample_value_kinds": {},
            }],
        }],
    }

    result = analyze_profile_quality(profile)
    columns = {item["column"]: item for item in result["tables"][0]["columns"]}

    assert result["status"] == "partially_assessed"
    assert columns["observed"]["assessment_status"] == "assessed_no_signal_detected"
    empty_column = result["tables"][1]["columns"][0]
    assert empty_column["assessment_status"] == "no_sample"
    assert result["summary"]["assessed_columns"] == 1
    assert result["summary"]["columns_without_detected_signals"] == 1
    assert result["summary"]["columns_without_sample"] == 1


def test_complete_small_table_is_assessed_when_sample_matches_catalog_row_estimate():
    profile = {
        "tables": [{
            "table_id": "T6", "schema": "lab", "table": "small_complete",
            "sampled_rows": 4, "approximate_row_count": 4,
            "columns": [{
                "column": "mostly_null", "data_type": "int",
                "sample_non_null_count": 2, "sample_null_ratio": 0.5,
                "sample_distinct_count": 1, "sample_distinct_ratio": 0.5,
                "sample_value_kinds": {"numeric": 2},
            }],
        }],
    }

    result = analyze_profile_quality(profile)
    column = result["tables"][0]["columns"][0]

    assert result["status"] == "assessed"
    assert result["summary"]["assessed_columns"] == 1
    assert column["assessment_status"] == "assessed_with_signals"
    assert column["sample_covers_estimated_table"] is True
    assert column["assessment_scope"] == "sample_matches_catalog_row_estimate"
    assert {item["code"] for item in column["signals"]} == {
        "high_null_ratio", "constant_column",
    }


def test_small_sample_is_not_assessed_when_catalog_estimate_is_larger():
    profile = {
        "tables": [{
            "table_id": "T7", "schema": "lab", "table": "not_complete",
            "sampled_rows": 4, "approximate_row_count": 40,
            "columns": [{
                "column": "value", "data_type": "int",
                "sample_non_null_count": 4, "sample_null_ratio": 0,
                "sample_distinct_count": 1, "sample_distinct_ratio": 0.25,
                "sample_value_kinds": {"numeric": 4},
            }],
        }],
    }

    column = analyze_profile_quality(profile)["tables"][0]["columns"][0]

    assert column["assessment_status"] == "insufficient_sample"
    assert column["sample_covers_estimated_table"] is False
