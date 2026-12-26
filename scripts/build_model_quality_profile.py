"""Merge planner and SQL evaluations into one task-aware model quality profile."""
import argparse
import json
import math
from pathlib import Path


def build_profile(
    model, planner, sql, required_ram_gb, required_vram_gb=0.0, retrieval=None
):
    if planner.get("dataset_version") != sql.get("dataset_version"):
        raise ValueError("evaluation reports must use the same golden dataset version")
    if sql.get("missing_predictions") or int(sql.get("evaluated", 0)) <= 0:
        raise ValueError("SQL evaluation report is incomplete")
    if retrieval is not None and retrieval.get("dataset_version") != planner.get("dataset_version"):
        raise ValueError("retrieval report must use the same golden dataset version")
    if retrieval is not None and (
        retrieval.get("missing_predictions") or int(retrieval.get("evaluated", 0)) <= 0
    ):
        raise ValueError("retrieval evaluation report is incomplete")
    task_scores = {
        "question_planning_exact": float(planner["exact_accuracy"]),
        "action_routing": float(planner["action_accuracy"]),
        "catalog_collection_selection": float(planner.get("catalog_collection_accuracy", planner["exact_accuracy"])),
        "semantic_operation": float(planner["operation_accuracy"]),
        "sql_feature_recall": float(sql["sql_feature_recall"]),
        "result_shape_accuracy": float(sql["result_shape_accuracy"]),
        "read_only_select_rate": float(sql["read_only_select_rate"]),
    }
    if retrieval is not None:
        task_scores["schema_retrieval_recall_at_k"] = float(retrieval["recall_at_k"])
    if any(not math.isfinite(value) or not 0 <= value <= 1 for value in task_scores.values()):
        raise ValueError("all task scores must be finite values between 0 and 1")
    if not math.isfinite(required_ram_gb) or required_ram_gb <= 0:
        raise ValueError("required_ram_gb must be a positive finite measurement")
    if not math.isfinite(required_vram_gb) or required_vram_gb < 0:
        raise ValueError("required_vram_gb must be a non-negative finite measurement")
    return {
        model: {
            "quality_score": sum(task_scores.values()) / len(task_scores),
            "task_scores": task_scores,
            "required_ram_gb": required_ram_gb,
            "required_vram_gb": required_vram_gb,
            "dataset_version": planner["dataset_version"],
        }
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--planner-report", type=Path, required=True)
    parser.add_argument("--sql-report", type=Path, required=True)
    parser.add_argument("--retrieval-report", type=Path)
    parser.add_argument("--required-ram-gb", type=float, required=True)
    parser.add_argument("--required-vram-gb", type=float, default=0.0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    planner = json.loads(args.planner_report.read_text(encoding="utf-8"))
    sql = json.loads(args.sql_report.read_text(encoding="utf-8"))
    retrieval = (
        json.loads(args.retrieval_report.read_text(encoding="utf-8"))
        if args.retrieval_report else None
    )
    profile = build_profile(
        args.model, planner, sql, args.required_ram_gb, args.required_vram_gb, retrieval
    )
    args.output.write_text(
        json.dumps(profile, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(profile, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
