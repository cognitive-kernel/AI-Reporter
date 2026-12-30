"""Open-vocabulary business-concept discovery boundary.

This module deliberately contains no business taxonomy, role dictionary, or
concept-to-column mapping. It exposes database-derived structural evidence to
the assistant, while the requested concept must be inferred from the current
database profile evidence, then independently validated.
"""
from collections import defaultdict
import math


def discover_business_concepts(
    profile, snapshot=None, candidate_ids=None, ollama=None, model=None,
    progress_callback=None, checkpoint_load=None, checkpoint_save=None, max_batches=None,
):
    """Build generic evidence and optionally infer free-form concepts with Ollama."""
    profile = profile if isinstance(profile, dict) else {}
    allowed = ({str(value) for value in candidate_ids}
               if candidate_ids is not None else None)
    tables = [item for item in profile.get("tables", []) if isinstance(item, dict)]
    data_relationships = (profile.get("data_relationships") or {}).get(
        "relationships", []
    )
    degree = defaultdict(int)
    for link in data_relationships:
        if not isinstance(link, dict):
            continue
        left = str(link.get("from_table_id") or "")
        right = str(link.get("to_table_id") or "")
        if left:
            degree[left] += 1
        if right:
            degree[right] += 1

    table_evidence = []
    for table in tables:
        table_id = str(table.get("table_id") or "")
        if not table_id or (allowed is not None and table_id not in allowed):
            continue
        columns = [item for item in table.get("columns", []) if isinstance(item, dict)]
        type_counts = defaultdict(int)
        for column in columns:
            data_type = str(column.get("data_type") or "").casefold()
            type_counts[data_type or "unknown"] += 1
        table_evidence.append({
            "table_id": table_id,
            "schema": table.get("schema"),
            "table": table.get("table"),
            "sampled_rows": int(table.get("sampled_rows") or 0),
            "approximate_row_count": table.get("approximate_row_count"),
            "profiled_column_count": len(columns),
            "data_type_distribution": dict(sorted(type_counts.items())),
            "sampled_relationship_degree": degree.get(table_id, 0),
            "column_profiles": [
                {
                    "column": column.get("column"),
                    "data_type": column.get("data_type"),
                    "sample_non_null_count": column.get("sample_non_null_count"),
                    "sample_null_ratio": column.get("sample_null_ratio"),
                    "sample_distinct_count": column.get("sample_distinct_count"),
                    "sample_distinct_ratio": column.get("sample_distinct_ratio"),
                    "sample_min": column.get("sample_min"),
                    "sample_max": column.get("sample_max"),
                    "sample_mean": column.get("sample_mean"),
                    "sample_min_length": column.get("sample_min_length"),
                    "sample_max_length": column.get("sample_max_length"),
                    "sample_value_kinds": column.get("sample_value_kinds", {}),
                    "sample_value_shape": (
                        column.get("sample_value_semantics") or {}
                    ).get("value_shape", {}),
                }
                for column in columns
            ],
            "validated": False,
        })

    from app.analysis.document_lifecycle import discover_document_lifecycle
    lifecycle = discover_document_lifecycle(profile, snapshot)
    result = {
        "method": "open_vocabulary_database_profile_evidence_v3",
        "hypotheses": [],
        "concepts": {},
        "table_profile_evidence": table_evidence,
        "header_detail_candidates": [],
        "document_lifecycle": lifecycle,
        "hypothesis_count": 0,
        "validated_concept_count": 0,
        "raw_values_disclosed": False,
        "limitations": [
            "No business concept is assigned from a predefined vocabulary or object-name mapping.",
            "The language model must infer open-vocabulary meaning from database-derived evidence.",
            "Structural and statistical patterns alone cannot prove a business meaning; live read-only validation is required.",
        ],
    }
    if ollama is not None and model:
        from app.analysis.autonomous_concept_discovery import discover_open_vocabulary_concepts
        generated = discover_open_vocabulary_concepts(profile, ollama, model, progress_callback=progress_callback, checkpoint_load=checkpoint_load, checkpoint_save=checkpoint_save, max_batches=max_batches, snapshot=snapshot)
        result.update(generated)
        result["table_profile_evidence"] = table_evidence
        result["document_lifecycle"] = lifecycle
    return result


def attach_open_vocabulary_hypotheses(analysis, profile, evidence=None):
    """Turn model-proposed opaque references into untrusted, auditable hypotheses.

    The concept label is free text returned for the current question. This
    function contains no business taxonomy and never resolves object names.
    Only table/column IDs that exist in the current profiled snapshot survive.
    """
    analysis = analysis if isinstance(analysis, dict) else {}
    profile = profile if isinstance(profile, dict) else {}
    result = dict(evidence) if isinstance(evidence, dict) else {}
    role = analysis.get("role")
    if not isinstance(role, str) or not role.strip() or role.strip().casefold() == "unknown":
        result.update({
            "method": "question_conditioned_open_vocabulary_hypotheses_v1",
            "hypotheses": [],
            "concepts": {},
            "hypothesis_count": 0,
            "validated_concept_count": 0,
        })
        return result

    table_profiles = {
        str(item.get("table_id")): item
        for item in profile.get("tables", [])
        if isinstance(item, dict) and item.get("table_id")
    }
    raw_tables = analysis.get("tables")
    if not isinstance(raw_tables, list):
        raw_tables = []

    def collect_column_ids(value):
        found = set()
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "column_id" and isinstance(child, str):
                    found.add(child)
                elif key == "column_ids" and isinstance(child, list):
                    found.update(item for item in child if isinstance(item, str))
                else:
                    found.update(collect_column_ids(child))
        elif isinstance(value, list):
            for child in value:
                found.update(collect_column_ids(child))
        return found

    hypotheses = []
    grouped = defaultdict(list)
    for candidate in raw_tables:
        if not isinstance(candidate, dict):
            continue
        table_id = str(candidate.get("table_id") or "")
        table = table_profiles.get(table_id)
        if not table:
            continue
        valid_column_ids = {
            f"{table_id}:C{index:04d}"
            for index, column in enumerate(table.get("columns") or [], start=1)
            if isinstance(column, dict)
        }
        candidate_refs = collect_column_ids({
            "candidate": candidate,
            "measures": analysis.get("measures", []),
            "dimensions": analysis.get("dimensions", []),
            "formula_components": analysis.get("formula_components", []),
            "validation_plan": (
                candidate.get("validation_plan")
                or analysis.get("validation_plan", {})
            ),
        })
        scoped_refs = sorted(item for item in candidate_refs if item in valid_column_ids)
        raw_plan = candidate.get("validation_plan") or analysis.get("validation_plan") or {}
        raw_checks = raw_plan.get("checks", []) if isinstance(raw_plan, dict) else []
        safe_checks = []
        if isinstance(raw_checks, list):
            for check in raw_checks[:12]:
                if not isinstance(check, dict) or check.get("column_id") not in scoped_refs:
                    continue
                metric = check.get("metric")
                operator = check.get("operator")
                if (not isinstance(metric, str)
                        or metric not in {"nonnull_ratio", "distinct_ratio", "min", "max", "mean", "stddev"}):
                    continue
                if (not isinstance(operator, str)
                        or operator not in {"gte", "lte", "eq", "between"}):
                    continue
                safe = {"column_id": check["column_id"], "metric": metric, "operator": operator}
                values = (
                    (("lower", check.get("lower")), ("upper", check.get("upper")))
                    if operator == "between" else (("value", check.get("value")),)
                )
                valid = True
                for key, value in values:
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        valid = False
                        break
                    try:
                        numeric_value = float(value)
                    except (OverflowError, ValueError):
                        valid = False
                        break
                    if not math.isfinite(numeric_value):
                        valid = False
                        break
                    safe[key] = numeric_value
                if valid and (operator != "between" or safe["lower"] <= safe["upper"]):
                    safe_checks.append(safe)
        hypothesis = {
            "concept": role.strip(),
            "table_id": table_id,
            "operation": analysis.get("operation"),
            "referenced_column_ids": scoped_refs,
            "reason": str(candidate.get("reason") or "")[:1000],
            "confidence": candidate.get("confidence"),
            "evidence_requirements": analysis.get("evidence_requirements", []),
            "validation_plan": {"checks": safe_checks},
            "ambiguities": analysis.get("ambiguities", []),
            "validated": False,
            "validated_business_meaning": False,
            "validation_status": "hypothesis_pending_independent_validation",
            "source": "question_conditioned_model_inference_over_opaque_database_evidence",
        }
        hypotheses.append(hypothesis)
        grouped[role.strip()].append({
            "table_id": table_id,
            "column_ids": scoped_refs,
            "validation_plan": {"checks": safe_checks},
            "reason": hypothesis["reason"],
            "confidence": hypothesis["confidence"],
            "validated": False,
        })

    result.update({
        "method": "question_conditioned_open_vocabulary_hypotheses_v1",
        "hypotheses": hypotheses,
        "concepts": dict(grouped),
        "hypothesis_count": len(hypotheses),
        "validated_concept_count": 0,
        "raw_values_disclosed": False,
        "limitations": list(result.get("limitations") or []) + [
            "Model-generated concept labels are hypotheses, not facts.",
            "Only opaque references present in the current profile are retained.",
            "Independent live checks establish data presence and coverage only; they do not prove business meaning.",
        ],
    })
    return result
