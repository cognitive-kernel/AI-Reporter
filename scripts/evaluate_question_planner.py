"""Evaluate bilingual question planning against a versioned golden set.

Usage: python scripts/evaluate_question_planner.py --model MODEL
This benchmark uses a synthetic catalog and never connects to a customer database.
"""
import argparse
import json
import math
from pathlib import Path

from app.ollama import OllamaClient
from app.services.question_planner import build_question_plan_messages, parse_question_plan

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "tests" / "fixtures" / "golden_questions.fa.json"
CONTEXT = {
    "catalog_summary": {"table_count": 8, "relationship_count": 7},
    "catalog_area_counts": {"tables": 8, "columns": 34, "foreign_keys": 7},
    "available_catalog_collections": [
        "tables", "views", "objects", "columns", "primary_keys", "foreign_keys",
        "relationships", "schemas", "dependencies", "procedure_result_columns",
        "function_signatures",
    ],
    "database_inventory": {
        "object_inventory": {
            "total_objects": 40, "schemas": 5, "tables": 8, "views": 3,
            "procedures": 4, "functions": 5, "triggers": 2,
            "procedure_result_columns": 7, "function_signature_rows": 8,
            "types": [
                {"type": "U", "type_desc": "USER_TABLE", "count": 8},
                {"type": "V", "type_desc": "VIEW", "count": 3},
                {"type": "P", "type_desc": "SQL_STORED_PROCEDURE", "count": 4},
            ],
        },
        "profile_coverage": {
            "total_tables": 8, "profiled_tables": 8,
            "view_profiles": {"total_views": 3, "profiled_views": 3, "complete": True},
        },
        "catalog_coverage": {"complete": True, "unavailable_areas": []},
    },
    "schema_context": {
        "tables": [
            {"table_id": "t_customer", "role": "customer", "columns": ["customer_id", "name", "city"]},
            {"table_id": "t_order", "role": "order", "columns": ["order_id", "customer_id", "created_at", "status"]},
            {"table_id": "t_invoice", "role": "invoice", "columns": ["invoice_id", "order_id", "amount", "paid_amount"]},
            {"table_id": "t_product", "role": "product", "columns": ["product_id", "code", "name"]},
            {"table_id": "t_movement", "role": "inventory_movement", "columns": ["movement_id", "product_id", "quantity", "created_at"]},
        ],
        "views": [
            {"object_type": "VIEW", "view_id": "v_summary", "columns": ["period", "amount"]},
        ],
        "relationships": [
            {"from": "t_order.customer_id", "to": "t_customer.customer_id"},
            {"from": "t_invoice.order_id", "to": "t_order.order_id"},
            {"from": "t_movement.product_id", "to": "t_product.product_id"},
        ],
    },
    "profile_summary": {"profiled_table_count": 5, "total_table_count": 5, "failed_table_count": 0},
    "profile_candidates": [],
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--context-size", type=int, default=8192)
    parser.add_argument("--threshold", type=float, default=0.8)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--quality-profile-output", type=Path)
    parser.add_argument("--required-ram-gb", type=float)
    parser.add_argument("--required-vram-gb", type=float, default=0.0)
    args = parser.parse_args()
    if not 0 <= args.threshold <= 1:
        parser.error("--threshold must be between 0 and 1")
    if args.timeout < 1 or args.context_size < 2048:
        parser.error("--timeout must be positive and --context-size must be at least 2048")
    if args.quality_profile_output and args.required_ram_gb is None:
        parser.error("--quality-profile-output requires --required-ram-gb measured on the target host")
    if args.required_ram_gb is not None and (
        not math.isfinite(args.required_ram_gb) or args.required_ram_gb <= 0
    ):
        parser.error("--required-ram-gb must be a positive finite measurement")
    if not math.isfinite(args.required_vram_gb) or args.required_vram_gb < 0:
        parser.error("--required-vram-gb must be a non-negative finite measurement")
    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    client = OllamaClient(args.base_url, args.timeout, args.context_size)
    rows = []
    for case in dataset["cases"]:
        try:
            messages = build_question_plan_messages(case["question"], CONTEXT)
            raw = client.chat(args.model, messages, response_format="json", max_output_tokens=512)
            plan = parse_question_plan(json.loads(raw))
            action_ok = plan["action"] == case["expected_action"]
            operation_ok = plan["semantic_operation"] == case["expected_operation"]
            expected_collection = case.get("expected_catalog_collection")
            actual_collection = (plan.get("catalog_request") or {}).get("collection")
            collection_ok = (
                expected_collection is None or actual_collection == expected_collection
            )
            rows.append({
                **case, "actual_action": plan["action"],
                "actual_operation": plan["semantic_operation"],
                "actual_catalog_collection": actual_collection,
                "action_correct": action_ok, "operation_correct": operation_ok,
                "catalog_collection_correct": collection_ok,
                "correct": action_ok and operation_ok and collection_ok, "error": None,
            })
        except Exception as exc:
            rows.append({
                **case, "actual_action": None, "actual_operation": None,
                "action_correct": False, "operation_correct": False,
                "catalog_collection_correct": False,
                "correct": False, "error": type(exc).__name__,
            })
    total = len(rows)
    report = {
        "dataset_version": dataset["version"], "model": args.model,
        "total": total,
        "action_accuracy": sum(row["action_correct"] for row in rows) / total if total else 0,
        "operation_accuracy": sum(row["operation_correct"] for row in rows) / total if total else 0,
        "catalog_collection_accuracy": (
            sum(
                row["catalog_collection_correct"] for row in rows
                if row.get("expected_catalog_collection")
            ) / sum(1 for row in rows if row.get("expected_catalog_collection"))
            if any(row.get("expected_catalog_collection") for row in rows) else 1.0
        ),
        "exact_accuracy": sum(row["correct"] for row in rows) / total if total else 0,
        "failures": [row for row in rows if not row["correct"]],
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    if args.quality_profile_output and args.required_ram_gb is not None:
        profile = {
            args.model: {
                "quality_score": report["exact_accuracy"],
                "task_scores": {
                    "question_planning_exact": report["exact_accuracy"],
                    "action_routing": report["action_accuracy"],
                    "semantic_operation": report["operation_accuracy"],
                    "catalog_collection_selection": report["catalog_collection_accuracy"],
                },
                "required_ram_gb": args.required_ram_gb,
                "required_vram_gb": args.required_vram_gb,
            }
        }
        args.quality_profile_output.write_text(
            json.dumps(profile, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return 0 if report["exact_accuracy"] >= args.threshold else 1


if __name__ == "__main__":
    raise SystemExit(main())
