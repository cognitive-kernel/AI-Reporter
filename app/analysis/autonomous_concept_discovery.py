"""Bounded, open-vocabulary concept inference during database scans.

All models receive allow-listed data-shape evidence and opaque references. Only a
loopback Ollama instance additionally receives bounded catalog identifiers,
constraints, and literal-redacted SQL AST projections. Raw rows, complete SQL
module definitions, and raw text samples are never sent.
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
            "items": {
                "type": "object",
                "properties": {
                    "concept": {"type": "string"},
                    "table_id": {"type": "string"},
                    "column_ids": {"type": "array", "items": {"type": "string"}},
                    "column_roles": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "column_id": {"type": "string"},
                                "role": {"type": "string"},
                                "reason": {"type": "string"},
                                "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                            },
                            "required": ["column_id", "role"],
                        },
                    },
                    "reason": {"type": "string"},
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
                "required": ["concept", "table_id", "column_ids", "column_roles", "reason", "confidence"],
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


def _project_batch(tables, relationships, allow_value_terms, allow_catalog_identifiers=False):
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
        projected_table = {
            "table_id": table_id,
            "sampled_rows": int(_finite(table.get("sampled_rows")) or 0),
            "approximate_row_count": int(_finite(table.get("approximate_row_count")) or 0),
            "column_count": int(_finite(table.get("column_count")) or len(columns)),
            "profiled_column_count": len(columns),
            "relationship_count": int(_finite(table.get("relationship_count")) or 0),
            "columns": safe_columns,
        }
        if allow_catalog_identifiers:
            projected_table["schema"] = str(table.get("schema") or "")[:128]
            projected_table["table"] = str(table.get("table") or "")[:128]
            for projected_column, original_column in zip(safe_columns, selected, strict=False):
                projected_column["name"] = str(original_column[1].get("column") or "")[:128]
        projected.append(projected_table)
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
        edge_projection = {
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
        }
        if allow_catalog_identifiers:
            edge_projection["from_column"] = str(left_column or "")[:128]
            edge_projection["to_column"] = str(right_column or "")[:128]
        edges.append(edge_projection)
    return {"tables": projected, "relationships": edges}



def _project_application_logic_context(snapshot, tables):
    """Project bounded, literal-redacted SQL AST evidence for local model reasoning."""
    if not isinstance(snapshot, dict):
        return {}
    targets = {
        (str(item.get("schema") or "").casefold(), str(item.get("table") or "").casefold())
        for item in tables if isinstance(item, dict)
    }
    module_analysis = snapshot.get("module_analysis") or {}
    modules = []
    for module in module_analysis.get("modules", []):
        if not isinstance(module, dict):
            continue
        references = {
            (str(item.get("schema") or "").casefold(), str(item.get("name") or "").casefold())
            for item in module.get("tables", []) if isinstance(item, dict)
        }
        if targets and not (targets & references):
            continue
        modules.append({
            "schema": str(module.get("schema") or "")[:128],
            "name": str(module.get("name") or "")[:128],
            "type_desc": str(module.get("type_desc") or "")[:64],
            "definition_status": module.get("definition_status"),
            "parse_status": module.get("parse_status"),
            "statement_count": int(module.get("statement_count") or 0),
            "select_count": int(module.get("select_count") or 0),
            "join_count": int(module.get("join_count") or 0),
            "tables": [
                {"schema": str(item.get("schema") or "")[:128],
                 "name": str(item.get("name") or "")[:128]}
                for item in module.get("tables", [])[:40] if isinstance(item, dict)
            ],
            "columns": [
                {"schema": str(item.get("schema") or "")[:128],
                 "table": str(item.get("table") or "")[:128],
                 "name": str(item.get("name") or "")[:128]}
                for item in module.get("columns", [])[:60] if isinstance(item, dict)
            ],
            "projections": [
                {
                    "alias": str(item.get("alias") or "")[:128],
                    "expression": str(item.get("expression") or "")[:500],
                    "expression_facts": item.get("expression_facts") or {},
                    "source_tables": (item.get("source_tables") or [])[:20],
                    "source_columns": (item.get("source_columns") or [])[:40],
                    "lineage_status": item.get("lineage_status"),
                }
                for item in module.get("projections", [])[:24] if isinstance(item, dict)
            ],
            "logic_evidence": [
                {
                    "clause": str(item.get("clause") or "")[:24],
                    "expression": str(item.get("expression") or "")[:500],
                    "expression_facts": item.get("expression_facts") or {},
                    "source_tables": (item.get("source_tables") or [])[:20],
                    "source_columns": (item.get("source_columns") or [])[:40],
                    "lineage_status": item.get("lineage_status"),
                }
                for item in module.get("logic_evidence", [])[:40] if isinstance(item, dict)
            ],
            "joins": [
                {
                    "join_type": item.get("join_type"),
                    "target_table": item.get("target_table"),
                    "equality_pairs": item.get("equality_pairs") or [],
                    "declared_fk_match_status": item.get("declared_fk_match_status"),
                }
                for item in module.get("join_evidence", [])[:16] if isinstance(item, dict)
            ],
            "catalog_dependencies": (module.get("catalog_dependencies") or [])[:40],
        })
        if len(modules) >= 8:
            break

    catalog = snapshot.get("catalog") or {}
    specifications = {
        "primary_keys": ("schema_name", "table_name"),
        "unique_constraints": ("schema_name", "table_name"),
        "check_constraints": ("schema_name", "table_name"),
        "default_constraints": ("schema_name", "table_name"),
        "indexes": ("schema_name", "table_name"),
    }
    constraints = {}
    for area, (schema_field, table_field) in specifications.items():
        selected = []
        for item in catalog.get(area, []):
            if not isinstance(item, dict):
                continue
            identity = (
                str(item.get(schema_field) or "").casefold(),
                str(item.get(table_field) or "").casefold(),
            )
            if identity not in targets:
                continue
            selected.append({
                key: item[key] for key in (
                    schema_field, table_field, "constraint_name", "column_name",
                    "key_ordinal", "name", "definition", "index_name", "type_desc",
                    "is_unique", "is_primary_key", "is_disabled", "is_not_trusted",
                    "is_included_column", "filter_definition",
                ) if key in item
            })
            if len(selected) >= 60:
                break
        if selected:
            constraints[area] = selected

    foreign_keys = []
    for item in catalog.get("foreign_keys", []):
        if not isinstance(item, dict):
            continue
        parent = (
            str(item.get("parent_schema") or "").casefold(),
            str(item.get("parent_table") or "").casefold(),
        )
        referenced = (
            str(item.get("referenced_schema") or "").casefold(),
            str(item.get("referenced_table") or "").casefold(),
        )
        if parent not in targets and referenced not in targets:
            continue
        foreign_keys.append({
            key: item[key] for key in (
                "parent_schema", "parent_table", "parent_column",
                "referenced_schema", "referenced_table", "referenced_column",
                "foreign_key_name", "constraint_column_id",
                "delete_referential_action_desc", "update_referential_action_desc",
                "is_disabled", "is_not_trusted",
            ) if key in item
        })
        if len(foreign_keys) >= 40:
            break

    return {
        "module_summary": module_analysis.get("summary") or {},
        "modules": modules,
        "constraints": constraints,
        "foreign_keys": foreign_keys,
        "raw_sql_definitions_included": False,
        "raw_row_values_included": False,
    }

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
    """Expose actionable, bounded Ollama failure details without leaking request data."""
    if type(exc).__name__ == "OllamaError":
        detail = " ".join(str(exc).split())
        status = re.search(r"HTTP\s+(\d{3})", detail, flags=re.IGNORECASE)
        message = ""
        body = detail.split(":", 2)[-1].strip()
        try:
            payload = json.loads(body)
            if isinstance(payload, dict):
                message = str(payload.get("error") or "")
        except (TypeError, ValueError):
            message = ""
        if not message:
            known = re.search(
                r"(model response exceeded the configured read timeout|"
                r"returned an empty response|invalid embedding count|"
                r"model not found|context length exceeded)",
                detail, flags=re.IGNORECASE,
            )
            message = known.group(1) if known else ""
        message = re.sub(r"https?://\S+|[A-Za-z]:\\[^\s]+", "[redacted]", message)
        message = re.sub(r"[^A-Za-z0-9 _.,:;()/-]", "", message)
        message = " ".join(message.split())[:180]
        prefix = f"OllamaError HTTP {status.group(1)}" if status else "OllamaError"
        return f"{prefix}: {message}" if message else prefix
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
        column_names_by_id = {
            f"{table_id}:C{index:04d}": str(column.get("column") or "")[:128]
            for index, column in enumerate(table.get("columns", []), start=1)
            if isinstance(column, dict)
        } if table is not None else {}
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
        raw_roles = item.get("column_roles")
        safe_roles = []
        if isinstance(raw_roles, list):
            for role_item in raw_roles[:32]:
                if not isinstance(role_item, dict):
                    continue
                role_column_id = role_item.get("column_id")
                role_name = " ".join(str(role_item.get("role") or "").split())[:100]
                if role_column_id not in allowed_ids or role_column_id not in column_ids or not role_name:
                    continue
                safe_roles.append({
                    "column_id": role_column_id,
                    "column": column_names_by_id.get(role_column_id, ""),
                    "role": role_name,
                    "reason": str(role_item.get("reason") or "")[:500],
                    "model_assessed_confidence": role_item.get("confidence")
                    if role_item.get("confidence") in {"low", "medium", "high"} else "low",
                    "confidence": "low",
                })
        result.append({
            "concept": concept,
            "table_id": table_id,
            "schema": str(table.get("schema") or "")[:128],
            "table": str(table.get("table") or "")[:128],
            "column_ids": column_ids,
            "reason": str(item.get("reason") or "")[:1000],
            "model_assessed_confidence": item.get("confidence")
            if isinstance(item.get("confidence"), str)
            and item.get("confidence") in {"low", "medium", "high"} else "low",
            "confidence": "low",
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
            "column_roles": safe_roles,
            "source": "scan_time_open_vocabulary_model_inference_with_local_catalog_context",
        })
    return result


def discover_open_vocabulary_concepts(profile, ollama, model, max_batches=None, progress_callback=None, checkpoint_load=None, checkpoint_save=None, snapshot=None):
    """Infer free-form concepts across the complete profiled catalog.

    ``max_batches`` is an explicit test/operator override. Normal database scans
    process every batch instead of silently limiting inference to 24 tables.
    """
    empty = {
        "method": "scan_time_open_vocabulary_inference_v9_qwen3_reasoning_budget",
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
    allow_catalog_identifiers = bool(snapshot) and allow_value_terms
    relationships = (
        (profile.get("data_relationships") or {}).get("relationships", [])
        if isinstance(profile, dict) else []
    )
    from app.analysis.semantic_context import build_contextual_inference_batches

    # Connected graphs carry cross-table and SQL-module context. Keep the primary
    # inference unit deliberately small for CPU-hosted local models; one-hop
    # summaries preserve graph-wide evidence without making each prompt huge.
    work_units = build_contextual_inference_batches(
        selected, relationships,
        max_tables=2 if relationships else 6,
        max_context_tables=8 if relationships else 24,
    )
    batches = [(key, tables) for key, tables, _context in work_units]
    context_by_key = {key: context for key, _tables, context in work_units}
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
    for batch_index, (batch_key, batch) in enumerate(batches, start=1):
        batch_started_at = time.monotonic()
        projected = _project_batch(
            batch, relationships, allow_value_terms,
            allow_catalog_identifiers=allow_catalog_identifiers,
        )
        contextual_evidence = context_by_key.get(batch_key) or {}
        projected["relationship_context"] = contextual_evidence
        if allow_catalog_identifiers:
            projected["application_logic_context"] = _project_application_logic_context(
                snapshot, batch
            )
        batch_table_ids = {str(item.get("table_id") or "") for item in batch}
        related_edges = [
            edge for edge in relationships if isinstance(edge, dict)
            and (
                str(edge.get("from_table_id") or "") in batch_table_ids
                or str(edge.get("to_table_id") or "") in batch_table_ids
            )
        ]
        generation_settings = {
            "temperature": getattr(ollama, "temperature", 0.0),
            "num_ctx": getattr(ollama, "num_ctx", 8192),
            "max_output_tokens": getattr(ollama, "max_output_tokens", 8192),
            "thinking_enabled": (
                bool(getattr(ollama, "thinking_enabled", True))
                if str(model).casefold().startswith("qwen3") else False
            ),
        }
        input_fingerprint = hashlib.sha256(json.dumps(
            {"version": "concept-inference-checkpoint-v14_configurable_generation",
             "model": model, "generation_settings": generation_settings,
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
                "Infer domain concepts and column roles from the combined evidence, not from names or "
                "data types alone. Use observed distributions, SQL types, relationship direction and "
                "cardinality, constraints, and redacted SQL AST evidence. Do not use a predefined business "
                "taxonomy. Analyze application logic before assigning table concepts: follow physical column "
                "lineage through CTEs; connect GROUP BY keys to aggregate outputs; inspect aggregate_evidence "
                "to identify the actual operands and arithmetic inside aggregates; inspect case_branch_evidence "
                "to identify columns used as decision predicates, comparison operators, logical combinations, "
                "and whether branch results are categorical literals or derived expressions. Combine these "
                "signals with observed value distributions and independently validated joins. JOIN participation "
                "or high distinctness alone does not make a column an entity identifier and does not establish "
                "a table's business concept. A numeric type alone does not make a column a measure. Distinguish "
                "row identifiers, cross-table references, grouping keys, signed operands, adjustment measures, "
                "state/category attributes, and derived outputs only when their evidence supports that role. "
                "For every returned table hypothesis, include column_roles for each relevant column; each role "
                "must cite the specific SQL/data evidence in its reason. Do not force a role where evidence is "
                "insufficient. Use alternative_interpretations and evidence_requirements to preserve ambiguity. "
                "Return JSON: {hypotheses:[{concept,table_id,column_ids,column_roles:[{column_id,role,reason,"
                "confidence}],reason,confidence,evidence_requirements,alternative_interpretations,"
                "validation_plan:{checks:[{column_id,metric,operator,value}]}]}. Propose at most two table "
                "concepts per table. Only use IDs present in this batch. Statistical checks must be falsifiable "
                "and domain-neutral. Allowed metrics: nonnull_ratio, distinct_ratio, min, max, mean, stddev. "
                "Operators: gte, lte, eq, between (lower,upper). Never include raw row values or literal text "
                "from SQL definitions."
            ),
            "evidence": projected,
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an independent database analyst. Use every supplied evidence layer, "
                    "including locally available catalog names and redacted application-logic ASTs, "
                    "but treat names as clues rather than proof. Distinguish table concepts from "
                    "column roles, preserve uncertainty, and never invent missing evidence. Return valid JSON only."
                ),
            },
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=False, separators=(",", ":"))},
        ]
        relationship_context = projected.get("relationship_context") or {}
        independent_context_present = bool(
            relationship_context.get("relationships")
            or projected.get("application_logic_context", {}).get("modules")
            or projected.get("application_logic_context", {}).get("constraints")
            or projected.get("application_logic_context", {}).get("foreign_keys")
        )
        empty_response_retry = False
        timeout_retry_seconds = None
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
                    if attempt and empty_response_retry:
                        attempt_messages = [*messages, {
                            "role": "user",
                            "content": (
                                "Your previous JSON was valid but proposed no hypotheses. "
                                "Re-examine the supplied independent evidence, especially relationship "
                                "direction, cardinality, shared entity references, SQL projection lineage, "
                                "and application operations. Trace aggregate inputs, arithmetic signs, CASE branches, "
                                "filters and CTE lineage back to physical table/column IDs. Identify what "
                                "each table contributes to the final operation and assign supported column "
                                "roles. Return low-confidence, evidence-backed hypotheses rather than "
                                "omitting them solely because the domain name is uncertain. Use exact IDs "
                                "supplied; never invent IDs or business facts. If a table has no defensible "
                                "interpretation from the supplied evidence, leave only that table without "
                                "a hypothesis."
                            ),
                        }]
                    elif attempt:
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
                    column_total = sum(len(item.get("columns", [])) for item in projected.get("tables", []))
                    is_qwen3_reasoning = str(model).casefold().startswith("qwen3")
                    if is_qwen3_reasoning:
                        # Thinking tokens and the final structured answer share
                        # Ollama's num_predict budget. Small budgets can produce
                        # reasoning without leaving any tokens for JSON content.
                        output_budget = min(4096, max(3072, 1024 + column_total * 128))
                    else:
                        output_budget = min(1536, max(768, 512 + column_total * 48))
                    if attempt and timeout_retry_seconds is None:
                        output_budget = min(8192 if is_qwen3_reasoning else 3072, output_budget * 2)
                    attempt_diagnostics = _new_inference_diagnostics()
                    try:
                        if callable(chat_with_metadata):
                            chat_options = {
                                "response_format": _CONCEPT_RESPONSE_SCHEMA,
                                "max_output_tokens": output_budget,
                            }
                            # Qwen3's reasoning mode is disabled by default in the
                            # shared client for fast routine calls. Semantic inference
                            # needs multi-step reasoning over graph and SQL evidence.
                            if str(model).casefold().startswith("qwen3"):
                                chat_options["think"] = bool(
                                    getattr(ollama, "thinking_enabled", True)
                                )
                            if timeout_retry_seconds is not None:
                                chat_options["timeout_seconds"] = timeout_retry_seconds
                            response_data = chat_with_metadata(
                                model, attempt_messages, **chat_options,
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
                        if (
                            not parsed
                            and attempt == 0
                            and independent_context_present
                        ):
                            empty_response_retry = True
                            if progress_callback:
                                progress_callback({
                                    "stage": "concept_inference",
                                    "event_type": "batch_retry",
                                    "message": (
                                        f"بسته {batch_index}: پاسخ مدل فاقد فرضیه بود؛ "
                                        "با تمرکز بر روابط و منطق مستقل SQL دوباره ارزیابی می‌شود"
                                    ),
                                    "batch_index": batch_index,
                                    "attempt": 2,
                                    "status": "running",
                                })
                            continue
                        break
                    except ValueError as exc:
                        if attempt >= _MAX_INVALID_RESPONSE_RETRIES:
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
                    except Exception as exc:
                        is_read_timeout = (
                            type(exc).__name__ == "OllamaError"
                            and "model response exceeded the configured read timeout"
                            in str(exc).casefold()
                        )
                        if (
                            not is_read_timeout or attempt >= _MAX_INVALID_RESPONSE_RETRIES
                            or not callable(chat_with_metadata)
                        ):
                            raise
                        configured_timeout = getattr(ollama, "timeout", 120)
                        try:
                            configured_timeout = int(configured_timeout)
                        except (TypeError, ValueError):
                            configured_timeout = 120
                        timeout_retry_seconds = min(600, max(300, configured_timeout * 2))
                        if progress_callback:
                            progress_callback({
                                "stage": "concept_inference",
                                "event_type": "batch_retry",
                                "message": (
                                    f"بسته {batch_index}: زمان پاسخ مدل کافی نبود؛ "
                                    f"تلاش مجدد با مهلت {timeout_retry_seconds} ثانیه"
                                ),
                                "batch_index": batch_index,
                                "attempt": attempt + 2,
                                "timeout_seconds": timeout_retry_seconds,
                                "status": "running",
                            })
                        continue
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
                and bool(hypotheses)
            ) else "completed_no_hypotheses" if (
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
            "catalog_identifiers_sent": allow_catalog_identifiers,
            "application_logic_context_sent": allow_catalog_identifiers,
        },
        "limitations": [
            "Every profiled table is submitted for inference unless an explicit max_batches override is supplied.",
            "Catalog identifiers and redacted module AST context are supplied only to loopback Ollama; remote Ollama receives opaque references.",
            "Unprofiled or truncated columns remain outside the inference evidence.",
            "A missing hypothesis is not evidence that a concept is absent.",
            "Model proposals remain unverified until independent SQL aggregates are executed.",
            "Passing statistical constraints does not prove semantic or business meaning.",
        ],
    })
    return empty
