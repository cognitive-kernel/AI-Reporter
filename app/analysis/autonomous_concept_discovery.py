"""Bounded, name-blind, open-vocabulary concept inference during database scans.

The model receives only an allow-listed projection of database-derived profiles:
opaque table/column IDs, SQL type families, aggregate statistics, and (only for
loopback Ollama) filtered low-cardinality tokens extracted from actual values.
No catalog identifiers, SQL fragments, raw rows, or raw text samples are sent.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections import defaultdict
from urllib.parse import urlparse


_NUMERIC_TYPES = {
    "tinyint", "smallint", "int", "bigint", "decimal", "numeric",
    "money", "smallmoney", "float", "real",
}
_DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time"}
_BUILTIN_TYPES = _NUMERIC_TYPES | _DATE_TYPES | {
    "bit", "char", "nchar", "varchar", "nvarchar", "text", "ntext",
    "binary", "varbinary", "image", "uniqueidentifier", "timestamp",
    "rowversion", "xml", "sql_variant", "geography", "geometry", "hierarchyid",
}


def _normalized_data_type(value):
    data_type = str(value or "").casefold()
    return data_type if data_type in _BUILTIN_TYPES else "user_defined_or_unknown"


_ALLOWED_METRICS = {"nonnull_ratio", "distinct_ratio", "min", "max", "mean", "stddev"}
_ALLOWED_OPERATORS = {"gte", "lte", "eq", "between"}
_BATCH_SIZE = 6
_MAX_COLUMNS_PER_TABLE = 16
_MAX_HYPOTHESES_PER_BATCH = 12
_MAX_INVALID_RESPONSE_RETRIES = 1

_CONCEPT_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "hypotheses": {
            "type": "array",
            "maxItems": 6,
            "items": {
                "type": "object",
                "properties": {
                    "concept": {"type": "string", "maxLength": 80},
                    "table_id": {"type": "string"},
                    "column_ids": {"type": "array", "maxItems": 16, "items": {"type": "string"}},
                    "reason": {"type": "string", "maxLength": 240},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                    "evidence_requirements": {"type": "array", "items": {"type": "string"}},
                    "alternative_interpretations": {"type": "array", "items": {"type": "string"}},
                    "validation_plan": {
                        "type": "object",
                        "properties": {
                            "checks": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "column_id": {"type": "string"},
                                        "metric": {"type": "string", "enum": sorted(_ALLOWED_METRICS)},
                                        "operator": {"type": "string", "enum": sorted(_ALLOWED_OPERATORS)},
                                        "value": {"type": "number"},
                                        "lower": {"type": "number"},
                                        "upper": {"type": "number"},
                                    },
                                    "required": ["column_id", "metric", "operator"],
                                },
                            },
                        },
                        "required": ["checks"],
                    },
                },
                "required": ["concept", "table_id", "column_ids", "reason", "confidence"],
            },
        },
    },
    "required": ["hypotheses"],
}


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _column_score(column):
    populated = _finite(column.get("sample_non_null_count")) or 0
    distinct = _finite(column.get("sample_distinct_count")) or 0
    ratio = _finite(column.get("sample_distinct_ratio")) or 0
    shape = (column.get("sample_value_semantics") or {}).get("value_shape") or {}
    pattern_count = sum(
        value for value in (shape.get("pattern_counts") or {}).values()
        if isinstance(value, int) and not isinstance(value, bool)
    )
    return populated + min(distinct, 100) * 2 + min(ratio, 1) * 20 + min(pattern_count, 100)


def _safe_column(column, column_id, allow_value_terms):
    data_type = _normalized_data_type(column.get("data_type"))
    item = {
        "column_id": column_id,
        "data_type": data_type[:40],
        "is_nullable": bool(column.get("is_nullable", True)),
        "is_identity": bool(column.get("is_identity", False)),
        "sample_non_null_count": int(_finite(column.get("sample_non_null_count")) or 0),
        "sample_null_ratio": _finite(column.get("sample_null_ratio")),
        "sample_distinct_count": int(_finite(column.get("sample_distinct_count")) or 0),
        "sample_distinct_ratio": _finite(column.get("sample_distinct_ratio")),
        "sample_value_kinds": {
            str(key)[:40]: int(value)
            for key, value in (column.get("sample_value_kinds") or {}).items()
            if isinstance(value, int) and not isinstance(value, bool)
        },
    }
    # Numeric/date bounds are aggregate evidence. Text min/max values are never
    # forwarded because they can contain names, identifiers, or sensitive text.
    if data_type in _NUMERIC_TYPES | _DATE_TYPES:
        for key in ("sample_min", "sample_max", "sample_mean"):
            value = column.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                item[key] = _finite(value)
            elif data_type in _DATE_TYPES and isinstance(value, str):
                item[key] = value[:32]
    shape = (column.get("sample_value_semantics") or {}).get("value_shape") or {}
    patterns = shape.get("pattern_counts") or {}
    item["value_shape"] = {
        "pattern_counts": {
            str(key)[:40]: int(value)
            for key, value in patterns.items()
            if isinstance(value, int) and not isinstance(value, bool)
        },
        "distinct_ratio": _finite(shape.get("distinct_ratio")),
        "min_text_length": _finite(shape.get("min_text_length")),
        "max_text_length": _finite(shape.get("max_text_length")),
        "mean_text_length": _finite(shape.get("mean_text_length")),
    }
    if allow_value_terms:
        semantics = column.get("sample_value_semantics") or {}
        tokens = semantics.get("observed_tokens") or []
        if isinstance(tokens, list):
            item["observed_category_tokens"] = [
                str(token)[:40] for token in tokens[:8]
                if isinstance(token, str) and re.fullmatch(r"[^\W\d_]{3,40}", token, re.UNICODE)
            ]
    return item


def _select_tables(profile):
    """Select every profiled table once; stable batching determines processing order."""
    tables = [item for item in profile.get("tables", []) if isinstance(item, dict)]
    selected = {}
    for item in tables:
        table_id = str(item.get("table_id") or "")
        if table_id:
            selected.setdefault(table_id, item)
    return [selected[key] for key in sorted(selected)]

def concept_inference_batch_key(table_id):
    """Stable checkpoint key for a table's fixed ID-range inference batch."""
    value = str(table_id or "")
    match = re.fullmatch(r"T(\d+)", value, flags=re.IGNORECASE)
    if match and int(match.group(1)) > 0:
        bucket = (int(match.group(1)) - 1) // _BATCH_SIZE
        return f"batch-{bucket:06d}"
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return f"table-{digest}"



def concept_inference_checkpoint_keys(table_id):
    """Return all stable checkpoint keys for a table's adaptive split tree."""
    base = concept_inference_batch_key(table_id)
    keys = {base}
    paths = [""]
    # The normal logical batch contains at most six tables, so at most three
    # binary split levels are possible before every leaf is a single table.
    for _ in range(3):
        next_paths = []
        for path in paths:
            for child in ("split-01", "split-02"):
                child_path = f"{path}/{child}" if path else child
                keys.add(f"{base}/{child_path}/{base}")
                next_paths.append(child_path)
        paths = next_paths
    return sorted(keys)

def _stable_inference_batches(tables):
    """Group stable table IDs into fixed ranges so inserts/deletes do not shift later batches."""
    numeric_groups = defaultdict(list)
    fallback = []
    for table in tables:
        table_id = str(table.get("table_id") or "")
        match = re.fullmatch(r"T(\d+)", table_id, flags=re.IGNORECASE)
        if match and int(match.group(1)) > 0:
            number = int(match.group(1))
            numeric_groups[(number - 1) // _BATCH_SIZE].append((number, table_id, table))
        else:
            fallback.append((table_id, table))

    batches = []
    for bucket, entries in sorted(numeric_groups.items()):
        entries.sort(key=lambda item: (item[0], item[1]))
        batches.append((f"batch-{bucket:06d}", [item[2] for item in entries]))
    for table_id, table in sorted(fallback, key=lambda item: item[0]):
        batches.append((concept_inference_batch_key(table_id), [table]))
    return sorted(batches, key=lambda item: item[0])


def _project_batch(tables, relationships, allow_value_terms):
    projected = []
    column_lookup = {}
    for table in tables:
        table_id = str(table.get("table_id") or "")
        if not table_id:
            continue
        columns = [
            (index, item) for index, item in enumerate(table.get("columns", []), start=1)
            if isinstance(item, dict)
        ]
        columns.sort(key=lambda pair: (_column_score(pair[1]), -pair[0]), reverse=True)
        selected = columns[:_MAX_COLUMNS_PER_TABLE]
        safe_columns = []
        for original_index, column in selected:
            column_id = f"{table_id}:C{original_index:04d}"
            column_lookup[(table_id, str(column.get("column") or "").casefold())] = column_id
            safe_columns.append(_safe_column(column, column_id, allow_value_terms))
        projected.append({
            "table_id": table_id,
            "sampled_rows": int(_finite(table.get("sampled_rows")) or 0),
            "approximate_row_count": int(_finite(table.get("approximate_row_count")) or 0),
            "column_count": int(_finite(table.get("column_count")) or len(columns)),
            "profiled_column_count": len(columns),
            "relationship_count": int(_finite(table.get("relationship_count")) or 0),
            "columns": safe_columns,
        })
    ids = {item["table_id"] for item in projected}
    edges = []
    for edge in relationships:
        if not isinstance(edge, dict):
            continue
        left = str(edge.get("from_table_id") or "")
        right = str(edge.get("to_table_id") or "")
        if left not in ids or right not in ids:
            continue
        left_column = (edge.get("from_table") or {}).get("column")
        right_column = (edge.get("to_table") or {}).get("column")
        edges.append({
            "from_table_id": left,
            "to_table_id": right,
            "from_column_id": column_lookup.get((left, str(left_column or "").casefold())),
            "to_column_id": column_lookup.get((right, str(right_column or "").casefold())),
            "evidence_type": str(edge.get("evidence_type") or "unknown")[:48],
            "verified": bool(edge.get("verified", False)),
            "confidence": _finite(edge.get("confidence_score", edge.get("confidence"))),
            "shared_distinct_value_count": int(
                _finite(edge.get("shared_distinct_value_count")) or 0
            ),
            "smaller_sample_coverage": _finite(edge.get("smaller_sample_coverage")),
            "larger_sample_coverage": _finite(edge.get("larger_sample_coverage")),
        })
    return {"tables": projected, "relationships": edges}


def _safe_plan(plan, allowed_ids):
    if not isinstance(plan, dict) or not isinstance(plan.get("checks"), list):
        return {"checks": []}
    checks = []
    for item in plan["checks"][:12]:
        if not isinstance(item, dict):
            continue
        column_id = item.get("column_id")
        metric = item.get("metric")
        operator = item.get("operator")
        if (not isinstance(column_id, str) or column_id not in allowed_ids
                or not isinstance(metric, str) or metric not in _ALLOWED_METRICS
                or not isinstance(operator, str) or operator not in _ALLOWED_OPERATORS):
            continue
        check = {"column_id": column_id, "metric": metric, "operator": operator}
        if operator == "between":
            lower, upper = _finite(item.get("lower")), _finite(item.get("upper"))
            if lower is None or upper is None or lower > upper:
                continue
            check.update({"lower": lower, "upper": upper})
        else:
            value = _finite(item.get("value"))
            if value is None:
                continue
            check["value"] = value
        checks.append(check)
    return {"checks": checks}


def _safe_inference_error(exc):
    """Expose stable, non-sensitive ValueError codes in live diagnostics."""
    if not isinstance(exc, ValueError):
        return type(exc).__name__
    detail = " ".join(str(exc).split())
    if detail and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", detail):
        return f"ValueError: {detail}"
    return "ValueError: details_available_in_server_log"


def _new_inference_diagnostics():
    return {
        "raw_hypothesis_count": 0,
        "rejected_hypothesis_count": 0,
        "rejection_reasons": {},
        "truncated_response_count": 0,
        "prompt_eval_token_count": 0,
        "response_eval_token_count": 0,
    }


def _record_hypothesis_rejection(diagnostics, reason, count=1):
    count = max(0, int(count))
    if not count:
        return
    diagnostics["rejected_hypothesis_count"] = (
        int(diagnostics.get("rejected_hypothesis_count") or 0) + count
    )
    reasons = diagnostics.setdefault("rejection_reasons", {})
    reasons[reason] = int(reasons.get(reason) or 0) + count


def _merge_inference_diagnostics(target, source):
    target["raw_hypothesis_count"] = (
        int(target.get("raw_hypothesis_count") or 0)
        + int(source.get("raw_hypothesis_count") or 0)
    )
    target["rejected_hypothesis_count"] = (
        int(target.get("rejected_hypothesis_count") or 0)
        + int(source.get("rejected_hypothesis_count") or 0)
    )
    reasons = target.setdefault("rejection_reasons", {})
    for reason, count in (source.get("rejection_reasons") or {}).items():
        reasons[reason] = int(reasons.get(reason) or 0) + int(count or 0)
    for field in (
        "truncated_response_count", "prompt_eval_token_count", "response_eval_token_count"
    ):
        target[field] = int(target.get(field) or 0) + int(source.get(field) or 0)


def _parse_response(raw, profile, allowed_columns_by_table, diagnostics=None):
    diagnostics = diagnostics if isinstance(diagnostics, dict) else _new_inference_diagnostics()
    diagnostics.setdefault("raw_hypothesis_count", 0)
    diagnostics.setdefault("rejected_hypothesis_count", 0)
    diagnostics.setdefault("rejection_reasons", {})
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("ollama_concept_response_is_not_json")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not match:
            raise ValueError("ollama_concept_response_is_not_json") from None
        try:
            payload = json.loads(match.group(0))
        except ValueError as exc:
            raise ValueError("ollama_concept_response_is_not_json") from exc
    items = payload.get("hypotheses") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise ValueError("ollama_concept_response_has_invalid_structure")
    diagnostics["raw_hypothesis_count"] += len(items)
    if len(items) > _MAX_HYPOTHESES_PER_BATCH:
        _record_hypothesis_rejection(
            diagnostics, "hypothesis_item_limit_exceeded",
            len(items) - _MAX_HYPOTHESES_PER_BATCH,
        )
    profile_by_id = {
        str(table.get("table_id")): table for table in profile.get("tables", [])
        if isinstance(table, dict) and table.get("table_id")
    }
    result = []
    for item in items[:_MAX_HYPOTHESES_PER_BATCH]:
        if not isinstance(item, dict):
            _record_hypothesis_rejection(diagnostics, "item_not_object")
            continue
        table_id = str(item.get("table_id") or "")
        table = profile_by_id.get(table_id)
        allowed_ids = set(allowed_columns_by_table.get(table_id, []))
        if table is None:
            _record_hypothesis_rejection(diagnostics, "unknown_table_id")
            continue
        if not allowed_ids:
            _record_hypothesis_rejection(diagnostics, "table_not_in_current_batch")
            continue
        raw_ids = item.get("column_ids")
        if not isinstance(raw_ids, list):
            _record_hypothesis_rejection(diagnostics, "column_ids_not_array")
            continue
        valid_raw_ids = [
            value for value in raw_ids
            if isinstance(value, str) and value in allowed_ids
        ]
        column_ids = sorted(set(valid_raw_ids))
        invalid_column_count = sum(
            1 for value in raw_ids
            if not isinstance(value, str) or value not in allowed_ids
        )
        if invalid_column_count:
            _record_hypothesis_rejection(
                diagnostics, "unknown_column_id", invalid_column_count
            )
        if not column_ids:
            _record_hypothesis_rejection(diagnostics, "no_valid_column_ids")
            continue
        concept = item.get("concept")
        if not isinstance(concept, str):
            _record_hypothesis_rejection(diagnostics, "invalid_concept")
            continue
        concept = " ".join(concept.split())[:120]
        if not concept or concept.casefold() in {"unknown", "none", "n/a"}:
            _record_hypothesis_rejection(diagnostics, "empty_concept")
            continue
        result.append({
            "concept": concept,
            "table_id": table_id,
            "column_ids": column_ids,
            "reason": str(item.get("reason") or "")[:1000],
            "confidence": item.get("confidence")
            if isinstance(item.get("confidence"), str)
            and item.get("confidence") in {"low", "medium", "high"} else "low",
            "evidence_requirements": [
                str(value)[:300] for value in (item.get("evidence_requirements") or [])[:8]
                if isinstance(value, str)
            ] if isinstance(item.get("evidence_requirements"), list) else [],
            "alternative_interpretations": [
                str(value)[:300] for value in (item.get("alternative_interpretations") or [])[:8]
                if isinstance(value, str)
            ] if isinstance(item.get("alternative_interpretations"), list) else [],
            "validation_plan": _safe_plan(item.get("validation_plan"), set(column_ids)),
            "validated": False,
            "validated_business_meaning": False,
            "validation_status": "hypothesis_pending_independent_validation",
            "source": "scan_time_open_vocabulary_model_inference_over_opaque_data_evidence",
        })
    return result


def discover_open_vocabulary_concepts(profile, ollama, model, max_batches=None, progress_callback=None, checkpoint_load=None, checkpoint_save=None, _checkpoint_prefix=""):
    """Infer free-form concepts across the complete profiled catalog.

    ``max_batches`` is an explicit test/operator override. Normal database scans
    process every batch instead of silently limiting inference to 24 tables.
    """
    empty = {
        "method": "scan_time_open_vocabulary_inference_v2_stable_batches",
        "hypotheses": [],
        "concepts": {},
        "hypothesis_count": 0,
        "validated_concept_count": 0,
        "raw_values_disclosed": False,
        "status": "unavailable",
        "attempted_batch_count": 0,
        "successful_batch_count": 0,
        "candidate_table_count": 0,
        "available_batch_count": 0,
        "processed_batch_count": 0,
        "raw_hypothesis_count": 0,
        "rejected_hypothesis_count": 0,
        "rejection_reasons": {},
        "zero_hypothesis_batch_count": 0,
        "rejected_only_batch_count": 0,
        "truncated_response_count": 0,
        "prompt_eval_token_count": 0,
        "response_eval_token_count": 0,
    }
    if ollama is None or not isinstance(model, str) or not model.strip():
        empty["reason"] = "ollama_model_unavailable"
        return empty
    selected = _select_tables(profile or {})
    empty["candidate_table_count"] = len(selected)
    if not selected:
        empty.update({"status": "completed", "reason": "no_profiled_tables"})
        return empty

    try:
        hostname = (urlparse(str(getattr(ollama, "base_url", "") or "")).hostname or "").casefold()
    except ValueError:
        hostname = ""
    allow_value_terms = hostname in {"127.0.0.1", "localhost", "::1"}
    relationships = (
        (profile.get("data_relationships") or {}).get("relationships", [])
        if isinstance(profile, dict) else []
    )
    batches = _stable_inference_batches(selected)
    empty["available_batch_count"] = len(batches)
    if max_batches is not None:
        batches = batches[:max(1, int(max_batches))]
    empty["processed_batch_count"] = len(batches)
    hypotheses = []
    errors = []
    completed_tables = 0
    completed_batch_durations = []
    if progress_callback:
        progress_callback({"stage": "concept_inference", "total_tables": len(selected), "total_batches": len(batches), "completed_tables": 0, "completed_batches": 0, "status": "running"})
    for batch_index, (base_batch_key, batch) in enumerate(batches, start=1):
        batch_key = (
            f"{_checkpoint_prefix}/{base_batch_key}"
            if _checkpoint_prefix else base_batch_key
        )
        batch_started_at = time.monotonic()
        projected = _project_batch(batch, relationships, allow_value_terms)
        batch_table_ids = {str(item.get("table_id") or "") for item in batch}
        related_edges = [
            edge for edge in relationships if isinstance(edge, dict)
            and (
                str(edge.get("from_table_id") or "") in batch_table_ids
                or str(edge.get("to_table_id") or "") in batch_table_ids
            )
        ]
        input_fingerprint = hashlib.sha256(json.dumps(
            {"version": "concept-inference-checkpoint-v4_rejection_diagnostics", "model": model,
             "evidence": projected, "related_relationships": related_edges},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
        ).encode("utf-8")).hexdigest()
        cached_batch = checkpoint_load(batch_key, input_fingerprint) if checkpoint_load else None
        if progress_callback:
            progress_callback({
                "stage": "concept_inference", "event_type": "batch_started",
                "message": f"بسته {batch_index} از {len(batches)}: آماده‌سازی شواهد {len(batch)} جدول",
                "batch_index": batch_index, "total_tables": len(selected),
                "total_batches": len(batches), "completed_tables": completed_tables,
                "completed_batches": batch_index - 1, "current_batch_tables": len(batch),
                "status": "running",
            })
        prompt = {
            "task": (
                "Infer any distinct, plausible domain concepts represented by these structures. "
                "Use only observed data shapes, distributions, SQL types, repeated category tokens, "
                "and relationship evidence. Do not infer from identifiers. Concepts are unrestricted "
                "free text; do not use a predefined business taxonomy. Do not force a label when "
                "evidence is weak. Return compact JSON with at most one primary hypothesis per "
                "table: {hypotheses:[{concept,table_id,column_ids,reason,confidence}]}. Keep concept "
                "and reason concise; omit optional fields. Only use IDs present in this batch. "
                "Do not include raw row values."
            ),
            "evidence": projected,
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an independent database discovery analyst. Object identifiers are "
                    "opaque references, never semantic evidence. Infer open-vocabulary concepts "
                    "from actual database-derived evidence only. Distinguish hypotheses from facts. "
                    "Do not invent missing evidence. Return valid JSON only."
                ),
            },
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=False, separators=(",", ":"))},
        ]
        if cached_batch is not None:
            if isinstance(cached_batch, dict):
                parsed = (
                    cached_batch.get("hypotheses")
                    if isinstance(cached_batch.get("hypotheses"), list) else []
                )
                cached_diagnostics = cached_batch.get("diagnostics")
                if isinstance(cached_diagnostics, dict):
                    _merge_inference_diagnostics(empty, cached_diagnostics)
                    if not parsed and cached_diagnostics.get("rejected_hypothesis_count"):
                        empty["rejected_only_batch_count"] += 1
                    elif not parsed:
                        empty["zero_hypothesis_batch_count"] += 1
            else:
                # Backward compatibility for list-only checkpoints; the v4
                # fingerprint forces old entries to be recomputed once.
                parsed = cached_batch if isinstance(cached_batch, list) else []
            hypotheses.extend(parsed)
            empty["successful_batch_count"] += 1
            if progress_callback:
                progress_callback({
                    "stage": "concept_inference", "event_type": "batch_reused",
                    "message": f"بسته {batch_index}: نتایج معتبر قبلی بازیابی شد؛ {len(parsed)} فرضیه",
                    "batch_index": batch_index, "status": "running",
                })
        else:
            empty["attempted_batch_count"] += 1
            batch_diagnostics = _new_inference_diagnostics()
            response_metrics = {}
            parsed = []
            diagnostics_merged = False
            try:
                allowed_columns_by_table = {
                    item["table_id"]: [
                        column["column_id"] for column in item.get("columns", [])
                    ]
                    for item in projected["tables"]
                }
                chat_with_metadata = getattr(ollama, "chat_with_metadata", None)
                for attempt in range(_MAX_INVALID_RESPONSE_RETRIES + 1):
                    attempt_messages = messages
                    if attempt:
                        rejection_feedback = ""
                        if batch_diagnostics["rejection_reasons"]:
                            rejection_feedback = (
                                " Rejection codes from the previous response: "
                                + json.dumps(
                                    batch_diagnostics["rejection_reasons"],
                                    ensure_ascii=False, sort_keys=True,
                                )
                                + "."
                            )
                        attempt_messages = [*messages, {
                            "role": "user",
                            "content": (
                                "The previous response was invalid, used unknown references, "
                                "or reached its output-token limit. Return compact JSON only, "
                                "with a top-level hypotheses array. Use exact table_id and "
                                "column_ids from this batch; do not invent or rename IDs. "
                                "Omit optional evidence_requirements, alternative_interpretations, "
                                "and validation_plan fields when they add no useful evidence."
                                + rejection_feedback
                            ),
                        }]
                    output_budget = 512 if attempt == 0 else 1024
                    attempt_diagnostics = _new_inference_diagnostics()
                    try:
                        if callable(chat_with_metadata):
                            response_data = chat_with_metadata(
                                model, attempt_messages,
                                response_format=_CONCEPT_RESPONSE_SCHEMA,
                                max_output_tokens=output_budget,
                            )
                            raw = response_data["content"]
                            response_metrics = {
                                "done_reason": str(response_data.get("done_reason") or ""),
                                "prompt_eval_count": int(
                                    response_data.get("prompt_eval_count") or 0
                                ),
                                "eval_count": int(response_data.get("eval_count") or 0),
                            }
                            batch_diagnostics["prompt_eval_token_count"] += (
                                response_metrics["prompt_eval_count"]
                            )
                            batch_diagnostics["response_eval_token_count"] += (
                                response_metrics["eval_count"]
                            )
                            if response_metrics["done_reason"] == "length":
                                batch_diagnostics["truncated_response_count"] += 1
                                raise ValueError(
                                    "ollama_concept_response_truncated_at_token_limit"
                                )
                        else:
                            raw = ollama.chat(
                                model, attempt_messages,
                                response_format=_CONCEPT_RESPONSE_SCHEMA,
                                max_output_tokens=output_budget,
                            )
                            response_metrics = {}
                        parsed = _parse_response(
                            raw, profile, allowed_columns_by_table, attempt_diagnostics
                        )
                        _merge_inference_diagnostics(batch_diagnostics, attempt_diagnostics)
                        if (
                            attempt_diagnostics["rejected_hypothesis_count"]
                            and not parsed
                        ):
                            raise ValueError(
                                "ollama_concept_response_hypotheses_rejected"
                            )
                        break
                    except ValueError as exc:
                        if attempt >= _MAX_INVALID_RESPONSE_RETRIES:
                            if (
                                str(exc) == "ollama_concept_response_truncated_at_token_limit"
                                and len(batch) > 1
                            ):
                                midpoint = max(1, len(batch) // 2)
                                child_batches = (batch[:midpoint], batch[midpoint:])
                                parsed = []
                                child_diagnostics = _new_inference_diagnostics()
                                for child_index, child_tables in enumerate(child_batches, start=1):
                                    child_profile = dict(profile)
                                    child_profile["tables"] = child_tables

                                    def report_child_progress(event, child_number=child_index):
                                        if not progress_callback:
                                            return
                                        child_event = dict(event)
                                        for field in (
                                            "total_tables", "total_batches",
                                            "completed_tables", "completed_batches",
                                        ):
                                            child_event.pop(field, None)
                                        child_event["message"] = (
                                            f"زیر‌بسته {batch_index}.{child_number}: "
                                            f"{child_event.get('message') or 'در حال پردازش'}"
                                        )
                                        progress_callback(child_event)

                                    child_result = discover_open_vocabulary_concepts(
                                        child_profile, ollama, model,
                                        progress_callback=report_child_progress,
                                        checkpoint_load=checkpoint_load,
                                        checkpoint_save=checkpoint_save,
                                        _checkpoint_prefix=f"{batch_key}/split-{child_index:02d}",
                                    )
                                    if child_result.get("status") != "completed":
                                        raise ValueError(
                                            "ollama_concept_response_split_child_failed"
                                        )
                                    parsed.extend(child_result.get("hypotheses") or [])
                                    for field in (
                                        "raw_hypothesis_count",
                                        "rejected_hypothesis_count",
                                        "truncated_response_count",
                                        "prompt_eval_token_count",
                                        "response_eval_token_count",
                                    ):
                                        child_diagnostics[field] += int(
                                            child_result.get(field) or 0
                                        )
                                    for reason, count in (
                                        child_result.get("rejection_reasons") or {}
                                    ).items():
                                        child_diagnostics["rejection_reasons"][reason] = (
                                            child_diagnostics["rejection_reasons"].get(reason, 0)
                                            + int(count or 0)
                                        )
                                _merge_inference_diagnostics(batch_diagnostics, child_diagnostics)
                                response_metrics = {
                                    "split_children": len(child_batches),
                                    "done_reason": "split_after_truncation",
                                }
                                break
                            raise
                        retry_reason = _safe_inference_error(exc)
                        if progress_callback:
                            progress_callback({
                                "stage": "concept_inference",
                                "event_type": "batch_retry",
                                "message": (
                                    f"بسته {batch_index}: پاسخ مدل معتبر نبود "
                                    f"({retry_reason})؛ تلاش مجدد"
                                ),
                                "batch_index": batch_index,
                                "attempt": attempt + 2,
                                "rejection_reasons": dict(
                                    batch_diagnostics["rejection_reasons"]
                                ),
                                "status": "running",
                            })
                _merge_inference_diagnostics(empty, batch_diagnostics)
                diagnostics_merged = True
                if not parsed:
                    if batch_diagnostics["rejected_hypothesis_count"]:
                        empty["rejected_only_batch_count"] += 1
                    else:
                        empty["zero_hypothesis_batch_count"] += 1
                if checkpoint_save:
                    checkpoint_save(batch_key, input_fingerprint, {
                        "hypotheses": parsed,
                        "diagnostics": batch_diagnostics,
                    })
                hypotheses.extend(parsed)
                empty["successful_batch_count"] += 1
                if progress_callback:
                    progress_callback({
                        "stage": "concept_inference", "event_type": "batch_completed",
                        "message": (
                            f"بسته {batch_index}: استنتاج مدل تکمیل شد؛ "
                            f"{len(parsed)} فرضیه پذیرفته شد؛ "
                            f"{batch_diagnostics['rejected_hypothesis_count']} مورد رد شد"
                        ),
                        "batch_index": batch_index,
                        "accepted_hypothesis_count": len(parsed),
                        "rejected_hypothesis_count": batch_diagnostics[
                            "rejected_hypothesis_count"
                        ],
                        "rejection_reasons": dict(batch_diagnostics["rejection_reasons"]),
                        **response_metrics,
                        "status": "running",
                    })
            except Exception as exc:
                if not diagnostics_merged:
                    _merge_inference_diagnostics(empty, batch_diagnostics)
                if not parsed and batch_diagnostics["rejected_hypothesis_count"]:
                    empty["rejected_only_batch_count"] += 1
                error_detail = _safe_inference_error(exc)
                errors.append(error_detail)
                if progress_callback:
                    progress_callback({
                        "stage": "concept_inference", "event_type": "batch_failed",
                        "message": (
                            f"بسته {batch_index}: خطا در استنتاج ({error_detail})؛ "
                            f"{batch_diagnostics['rejected_hypothesis_count']} فرضیه رد شد"
                        ),
                        "batch_index": batch_index,
                        "rejected_hypothesis_count": batch_diagnostics[
                            "rejected_hypothesis_count"
                        ],
                        "rejection_reasons": dict(batch_diagnostics["rejection_reasons"]),
                        "status": "running",
                    })
        completed_tables += len(batch)
        batch_duration = max(0.0, time.monotonic() - batch_started_at)
        completed_batch_durations.append(batch_duration)
        average_batch_duration = sum(completed_batch_durations) / len(completed_batch_durations)
        remaining_batches = max(0, len(batches) - batch_index)
        estimated_remaining_seconds = round(average_batch_duration * remaining_batches, 1)
        if progress_callback:
            progress_callback({
                "stage": "concept_inference", "event_type": "batch_progress",
                "message": f"پیشرفت استنتاج: {completed_tables} از {len(selected)} جدول؛ "
                           f"{empty['successful_batch_count']} بسته موفق",
                "total_tables": len(selected), "total_batches": len(batches),
                "completed_tables": completed_tables, "completed_batches": batch_index,
                "hypothesis_count": len(hypotheses),
                "successful_batches": empty["successful_batch_count"],
                "raw_hypothesis_count": empty["raw_hypothesis_count"],
                "rejected_hypothesis_count": empty["rejected_hypothesis_count"],
                "zero_hypothesis_batch_count": empty["zero_hypothesis_batch_count"],
                "rejected_only_batch_count": empty["rejected_only_batch_count"],
                "batch_duration_seconds": round(batch_duration, 2),
                "estimated_remaining_seconds": estimated_remaining_seconds,
                "status": "running",
            })

    grouped = defaultdict(list)
    for hypothesis in hypotheses:
        candidate = {
            "table_id": hypothesis["table_id"],
            "column_ids": hypothesis["column_ids"],
            "validation_plan": hypothesis["validation_plan"],
            "reason": hypothesis["reason"],
            "confidence": hypothesis["confidence"],
        }
        grouped[hypothesis["concept"]].append(candidate)

    empty.update({
        "model": model,
        "hypotheses": hypotheses,
        "concepts": dict(grouped),
        "hypothesis_count": len(hypotheses),
        "available_batch_count": empty["available_batch_count"],
        "processed_batch_count": empty["processed_batch_count"],
        "status": (
            "completed" if (
                empty["successful_batch_count"] == len(batches)
                and sum(len(batch) for _, batch in batches) == len(selected)
            ) else "partial" if empty["successful_batch_count"] else "failed"
        ),
        "errors": errors[:8],
        "raw_values_disclosed": False,
        "selection": {
            "strategy": "stable_table_id_ranges_with_profile_wide_coverage",
            "profiled_tables": len(selected),
            "analyzed_tables": sum(len(batch) for _, batch in batches),
            "omitted_profiled_tables": max(
                0, len(selected) - sum(len(batch) for _, batch in batches)
            ),
            "full_profile_coverage": sum(len(batch) for _, batch in batches) == len(selected),
            "batch_size": _BATCH_SIZE,
            "maximum_columns_per_table": _MAX_COLUMNS_PER_TABLE,
            "value_terms_sent": allow_value_terms,
        },
        "limitations": [
            "Every profiled table is submitted for inference unless an explicit max_batches override is supplied.",
            "Unprofiled or truncated columns remain outside the inference evidence.",
            "A missing hypothesis is not evidence that a concept is absent.",
            "Model proposals remain unverified until independent SQL aggregates are executed.",
            "Passing statistical constraints does not prove semantic or business meaning.",
        ],
    })
    return empty
