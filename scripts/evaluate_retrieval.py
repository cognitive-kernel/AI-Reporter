"""Score real retrieval traces against the bilingual schema-role golden set.

Predictions JSON format: [{"id":"fa-01","retrieved_table_roles":["invoice","order"]}, ...]
"""
import argparse
import json
from pathlib import Path

from app.evaluation.metrics import mean_reciprocal_rank, recall_at_k

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "tests" / "fixtures" / "golden_questions.fa.json"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.k < 1:
        parser.error("--k must be a positive integer")
    golden = json.loads(DATASET.read_text(encoding="utf-8"))
    predictions = json.loads(args.predictions.read_text(encoding="utf-8"))
    by_id = {
        row["id"]: row for row in predictions
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    evaluated = []
    missing = []
    for case in golden["cases"]:
        expected = case.get("expected_table_roles") or []
        if not expected:
            continue
        prediction = by_id.get(case["id"])
        if prediction is None:
            missing.append(case["id"])
            retrieved = []
        else:
            retrieved = prediction.get("retrieved_table_roles") or []
        evaluated.append({
            "id": case["id"], "expected": expected, "retrieved": retrieved,
            "recall_at_k": recall_at_k(expected, retrieved, args.k),
        })
    count = len(evaluated)
    report = {
        "dataset_version": golden["version"],
        "k": args.k,
        "evaluated": count,
        "missing_predictions": missing,
        "recall_at_k": (
            sum(row["recall_at_k"] for row in evaluated) / count if count else 0
        ),
        "mean_reciprocal_rank": mean_reciprocal_rank([
            {"expected": row["expected"], "retrieved": row["retrieved"]}
            for row in evaluated
        ]),
        "details": evaluated,
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0 if count and not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
