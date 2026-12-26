"""Evaluate generated SQL shape against the bilingual golden question set."""
import argparse
import json
from pathlib import Path

import sqlglot
from sqlglot import exp

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "tests" / "fixtures" / "golden_questions.fa.json"


def _parsed_sql_features(tree):
    features = set()
    if isinstance(tree, exp.Select):
        features.add("SELECT")
    if tree.args.get("group") is not None:
        features.add("GROUP BY")
    if tree.args.get("order") is not None:
        features.add("ORDER BY")
    for node in tree.walk():
        if isinstance(node, exp.Exists):
            features.add("EXISTS")
        if isinstance(node, exp.Func):
            name = str(node.sql_name()).upper()
            if name in {"AVG", "COUNT", "MAX", "MIN", "SUM"}:
                features.add(name)
    return features


def evaluate_case(case, prediction):
    sql = str((prediction or {}).get("sql") or "").strip()
    expected_features = [str(item).upper() for item in case.get("expected_sql_features", [])]
    expected_columns = {str(item).casefold() for item in case.get("expected_result_columns", [])}
    parsed_features = set()
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item is not None] if sql else []
        read_only_select = (
            len(statements) == 1
            and isinstance(statements[0], exp.Select)
        )
        if len(statements) == 1:
            parsed_features = _parsed_sql_features(statements[0])
    except sqlglot.errors.ParseError:
        read_only_select = False
    matched_features = [feature for feature in expected_features if feature in parsed_features]
    actual_columns = {
        str(item).casefold()
        for item in (prediction or {}).get("result_columns", [])
    }
    return {
        "id": case["id"],
        "read_only_select": read_only_select,
        "expected_sql_features": expected_features,
        "matched_sql_features": matched_features,
        "expected_result_columns": sorted(expected_columns),
        "actual_result_columns": sorted(actual_columns),
        "sql_feature_recall": (
            len(matched_features) / len(expected_features) if expected_features else 1.0
        ),
        "result_shape_match": expected_columns == actual_columns,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    golden = json.loads(DATASET.read_text(encoding="utf-8"))
    predictions = json.loads(args.predictions.read_text(encoding="utf-8"))
    by_id = {
        row["id"]: row for row in predictions
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    details = [
        evaluate_case(case, by_id.get(case["id"]))
        for case in golden["cases"]
        if case.get("expected_sql_features") or case.get("expected_result_columns")
    ]
    count = len(details)
    report = {
        "dataset_version": golden["version"],
        "evaluated": count,
        "missing_predictions": [
            item["id"] for item in details if item["id"] not in by_id
        ],
        "read_only_select_rate": sum(item["read_only_select"] for item in details) / count if count else 0,
        "sql_feature_recall": sum(item["sql_feature_recall"] for item in details) / count if count else 0,
        "result_shape_accuracy": sum(item["result_shape_match"] for item in details) / count if count else 0,
        "details": details,
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0 if count and not report["missing_predictions"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
