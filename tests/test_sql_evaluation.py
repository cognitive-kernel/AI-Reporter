from scripts.evaluate_sql_outputs import evaluate_case


def test_sql_evaluation_checks_read_only_select_features_and_result_shape():
    case = {
        "id": "fa-01",
        "expected_sql_features": ["SUM"],
        "expected_result_columns": ["value"],
    }
    result = evaluate_case(
        case,
        {
            "sql": "SELECT SUM([Amount]) AS [value] FROM [dbo].[Invoice]",
            "result_columns": ["value"],
        },
    )
    assert result["read_only_select"] is True
    assert result["matched_sql_features"] == ["SUM"]
    assert result["result_shape_match"] is True


def test_sql_evaluation_rejects_non_select_statements():
    case = {
        "id": "fa-02",
        "expected_sql_features": ["COUNT"],
        "expected_result_columns": ["value"],
    }
    result = evaluate_case(
        case,
        {"sql": "DELETE FROM [dbo].[Orders]", "result_columns": []},
    )
    assert result["read_only_select"] is False
    assert result["sql_feature_recall"] == 0
    assert result["result_shape_match"] is False
