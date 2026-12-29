"""Compare semantic-analysis predictions with the test lab's independent ground truth."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def score_category(expected_items, predicted_items):
    expected = set(expected_items)
    predicted = set(predicted_items)
    true_positive = len(expected & predicted)
    false_positive = len(predicted - expected)
    false_negative = len(expected - predicted)
    precision = true_positive / (true_positive + false_positive) if predicted else (1.0 if not expected else 0.0)
    recall = true_positive / (true_positive + false_negative) if expected else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if precision + recall else 0.0
    total = true_positive + false_positive + false_negative
    error_rate = (false_positive + false_negative) / total if total else 0.0
    return {
        "expected": len(expected),
        "predicted": len(predicted),
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "error_rate": round(error_rate, 4),
        "exact_match": expected == predicted,
    }


def evaluate(expected_document, prediction_document):
    expected_categories = expected_document["categories"]
    predicted_categories = prediction_document.get("categories", {})
    results = {
        category: score_category(items, predicted_categories.get(category, []))
        for category, items in expected_categories.items()
    }
    totals = {
        key: sum(result[key] for result in results.values())
        for key in ("true_positive", "false_positive", "false_negative")
    }
    totals["precision"] = (
        totals["true_positive"] / (totals["true_positive"] + totals["false_positive"])
        if totals["true_positive"] + totals["false_positive"] else 1.0
    )
    totals["recall"] = (
        totals["true_positive"] / (totals["true_positive"] + totals["false_negative"])
        if totals["true_positive"] + totals["false_negative"] else 1.0
    )
    p, r = totals["precision"], totals["recall"]
    totals["f1"] = 2 * p * r / (p + r) if p + r else 0.0
    totals["error_rate"] = (
        (totals["false_positive"] + totals["false_negative"])
        / (totals["true_positive"] + totals["false_positive"] + totals["false_negative"])
        if totals["true_positive"] + totals["false_positive"] + totals["false_negative"] else 0.0
    )
    return {"benchmark_id": expected_document["benchmark_id"], "categories": results, "overall": {
        key: round(value, 4) if isinstance(value, float) else value
        for key, value in totals.items()
    }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    expected = json.loads(args.expected.read_text(encoding="utf-8"))
    predictions = json.loads(args.predictions.read_text(encoding="utf-8"))
    report = evaluate(expected, predictions)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
