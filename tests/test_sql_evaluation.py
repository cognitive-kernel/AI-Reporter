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


def test_sql_evaluation_does_not_count_function_names_inside_literals_or_comments():
    case = {
        "id": "fa-03",
        "expected_sql_features": ["SUM", "COUNT"],
        "expected_result_columns": ["note"],
    }
    result = evaluate_case(
        case,
        {
            "sql": "SELECT 'SUM(Amount)' AS [note] -- COUNT(*)" + "\n",
            "result_columns": ["note"],
        },
    )

    assert result["read_only_select"] is True
    assert result["matched_sql_features"] == []
    assert result["sql_feature_recall"] == 0


def test_sql_evaluation_detects_aggregate_group_and_order_from_ast():
    case = {
        "id": "fa-04",
        "expected_sql_features": ["SUM", "GROUP BY", "ORDER BY"],
        "expected_result_columns": ["category", "total"],
    }
    result = evaluate_case(
        case,
        {
            "sql": (
                "SELECT [Category] AS [category], SUM([Amount]) AS [total] "
                "FROM [dbo].[Invoice] GROUP BY [Category] ORDER BY [category]"
            ),
            "result_columns": ["category", "total"],
        },
    )

    assert result["matched_sql_features"] == ["SUM", "GROUP BY", "ORDER BY"]
    assert result["sql_feature_recall"] == 1
