"""Compare two retrieval strategies on the same bilingual golden questions."""
import argparse
import json
from pathlib import Path

from app.evaluation.metrics import mean_reciprocal_rank, recall_at_k

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "tests" / "fixtures" / "golden_questions.fa.json"


def score(predictions, cases, k):
    by_id = {
        row["id"]: row for row in predictions
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    rows = []
    missing = []
    for case in cases:
        expected = case.get("expected_table_roles") or []
        if not expected:
            continue
        item = by_id.get(case["id"])
        retrieved = (item or {}).get("retrieved_table_roles") or []
        if item is None:
            missing.append(case["id"])
        rows.append({
            "id": case["id"],
            "recall_at_k": recall_at_k(expected, retrieved, k),
            "expected": expected,
            "retrieved": retrieved,
        })
    count = len(rows)
    return {
        "evaluated": count,
        "missing_predictions": missing,
        "recall_at_k": sum(row["recall_at_k"] for row in rows) / count if count else 0.0,
        "mean_reciprocal_rank": mean_reciprocal_rank(rows),
        "details": rows,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--baseline-name", default="baseline")
    parser.add_argument("--candidate-name", default="candidate")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.k < 1:
        parser.error("--k must be a positive integer")
    golden = json.loads(DATASET.read_text(encoding="utf-8"))
    baseline = score(json.loads(args.baseline.read_text(encoding="utf-8")), golden["cases"], args.k)
    candidate = score(json.loads(args.candidate.read_text(encoding="utf-8")), golden["cases"], args.k)
    report = {
        "dataset_version": golden["version"],
        "k": args.k,
        args.baseline_name: baseline,
        args.candidate_name: candidate,
        "delta": {
            "recall_at_k": candidate["recall_at_k"] - baseline["recall_at_k"],
            "mean_reciprocal_rank": candidate["mean_reciprocal_rank"] - baseline["mean_reciprocal_rank"],
        },
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0 if (
        baseline["evaluated"] and candidate["evaluated"]
        and not baseline["missing_predictions"]
        and not candidate["missing_predictions"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
