"""Conservative discovery of review-only business formula candidates.

Candidates require a visible SQL module projection, exact catalog bindings, and
profiled column evidence. The module AST is never treated as proof of business meaning.
"""
from __future__ import annotations

import math
import re

import sqlglot
from sqlglot import exp

from app.analysis.business_rule_dsl import validate_business_rule_dsl
from app.analysis.formula_registry import FormulaDefinitionError, parse_formula


def _to_dsl(node):
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Column):
        if node.table or node.db or node.catalog:
            raise ValueError("qualified_column_reference_not_supported")
        return {"op": "column", "name": str(node.name)}
    if isinstance(node, exp.Literal) and not node.is_string:
        raw = str(node.this)
        value = float(raw) if any(char in raw.casefold() for char in (".", "e")) else int(raw)
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("non_finite_formula_literal")
        return {"op": "number", "value": value}
    operators = {
        exp.Add: "add",
        exp.Sub: "subtract",
        exp.Mul: "multiply",
        exp.Div: "divide",
    }
    for kind, name in operators.items():
        if isinstance(node, kind):
            return {
                "op": name,
                "left": _to_dsl(node.this),
                "right": _to_dsl(node.expression),
            }
    raise ValueError("unsupported_formula_expression")


def _safe_name(value, fallback):
    raw = re.sub(r"[^A-Za-z0-9_]+", "_", str(value or "")).strip("_")
    if not raw or not raw[0].isalpha() and raw[0] != "_":
        raw = "rule_" + raw
    return (raw or fallback)[:128]


def discover_business_rule_candidates(snapshot, profile):
    """Return bounded, non-executable hypotheses supported by AST, catalog and profiling."""
    catalog = (snapshot or {}).get("catalog", {})
    module_analysis = (snapshot or {}).get("module_analysis", {})
    modules = module_analysis.get("modules", []) if isinstance(module_analysis, dict) else []
    profile_tables = (profile or {}).get("tables", [])
    profiled = {
        (str(item.get("schema") or "").casefold(), str(item.get("table") or "").casefold()): item
        for item in profile_tables
        if isinstance(item, dict) and not item.get("profiling_error")
    }
    catalog_tables = {
        (str(item.get("schema_name") or "").casefold(),
         str(item.get("name") or item.get("table_name") or "").casefold())
        for area in ("objects", "table_details")
        for item in catalog.get(area, [])
        if isinstance(item, dict)
    }
    catalog_columns = {}
    for item in catalog.get("columns", []):
        if not isinstance(item, dict):
            continue
        key = (str(item.get("schema_name") or "").casefold(),
               str(item.get("object_name") or "").casefold())
        name = str(item.get("column_name") or "")
        if name:
            catalog_columns.setdefault(key, {})[name.casefold()] = {
                "name": name, "data_type": str(item.get("data_type") or "").casefold(),
            }

    candidates = []
    seen = set()
    for module in modules:
        if not isinstance(module, dict) or module.get("parse_status") != "parsed":
            continue
        references = module.get("tables") or []
        if len(references) != 1:
            continue
        reference = references[0]
        if not isinstance(reference, dict) or reference.get("database"):
            continue
        schema = str(reference.get("schema") or "").strip()
        table = str(reference.get("name") or "").strip()
        table_key = (schema.casefold(), table.casefold())
        if not schema or not table or table_key not in catalog_tables:
            continue
        columns = catalog_columns.get(table_key, {})
        table_profile = profiled.get(table_key)
        if not columns or not table_profile:
            continue
        profile_columns = {
            str(item.get("column") or "").casefold(): item
            for item in table_profile.get("columns", []) if isinstance(item, dict)
        }
        for index, projection in enumerate(module.get("projections") or []):
            if not isinstance(projection, dict):
                continue
            facts = projection.get("expression_facts") or {}
            referenced = facts.get("referenced_columns") or []
            if (
                not facts.get("formula_candidate")
                or not facts.get("arithmetic_operators")
                or facts.get("aggregate_functions")
                or facts.get("functions")
                or facts.get("contains_case_expression")
                or facts.get("contains_cast")
                or not referenced
            ):
                continue
            normalized_refs = {str(name).casefold() for name in referenced}
            if not normalized_refs.issubset(columns) or not normalized_refs.issubset(profile_columns):
                continue
            profile_evidence = []
            sufficient_profile_evidence = True
            for name in sorted(normalized_refs):
                item = profile_columns[name]
                profile_evidence.append({
                    "column": columns[name]["name"],
                    "data_type": item.get("data_type"),
                    "semantic_roles": list(item.get("semantic_roles") or [])[:12],
                    "sample_non_null_count": item.get("sample_non_null_count"),
                    "sample_distinct_count": item.get("sample_distinct_count"),
                    "sample_value_kinds": item.get("sample_value_kinds") or {},
                })
                if not item.get("sample_non_null_count"):
                    sufficient_profile_evidence = False
            if not sufficient_profile_evidence:
                continue
            expression = str(projection.get("expression") or "").strip()
            if not expression or len(expression) > 500:
                continue
            try:
                parsed = sqlglot.parse_one(expression, read="tsql")
                if isinstance(parsed, exp.Alias):
                    parsed = parsed.this
                validated_formula = parse_formula(
                    parsed.sql(dialect="tsql", pretty=False),
                    [item["name"] for item in columns.values()],
                )
                measure = _to_dsl(parsed)
                definition = {
                    "dsl_version": 1,
                    "scope": {"schema": schema, "table": table},
                    "measure": measure,
                    "conditions": [],
                    "effective_date": None,
                    "status": None,
                    "unit": {"code": "unspecified"},
                    "currency": {"code": "unspecified", "conversion_policy": "none"},
                    "scale": "1",
                    "candidate_metadata": {
                        "business_meaning_validated": False,
                        "unit_and_currency_unverified": True,
                    },
                }
                definition = validate_business_rule_dsl(
                    definition,
                    {item["name"]: item["data_type"] for item in columns.values()},
                )
            except (sqlglot.errors.ParseError, FormulaDefinitionError, ValueError, TypeError):
                continue
            alias = projection.get("alias") or f"projection_{index + 1}"
            candidate_name = _safe_name(
                f"{module.get('name')}_{alias}", f"candidate_{index + 1}"
            )
            key = (schema.casefold(), table.casefold(), candidate_name.casefold(),
                   validated_formula["expression"].casefold())
            if key in seen:
                continue
            seen.add(key)
            candidates.append({
                "candidate_name": candidate_name,
                "definition": definition,
                "evidence": {
                    "method": "multi_source_static_formula_candidate_v1",
                    "sources": [
                        "visible_sql_module_ast",
                        "current_sqlserver_catalog",
                        "current_data_profile",
                    ],
                    "module": {
                        "schema": str(module.get("schema") or "")[:128],
                        "name": str(module.get("name") or "")[:128],
                        "type_desc": str(module.get("type_desc") or "")[:64],
                        "projection_alias": str(alias)[:128],
                    },
                    "referenced_columns": sorted(columns[name]["name"] for name in normalized_refs),
                    "profile_columns": profile_evidence,
                    "limitations": [
                        "A static SQL expression is evidence of implemented logic, not proof of business meaning.",
                        "Unit, currency, filters, effective-date semantics and lifecycle rules are unverified.",
                        "The candidate is not executable until independently reviewed and approved.",
                    ],
                    "business_meaning_validated": False,
                },
                "proposed_by": "automated_static_analysis",
            })
            if len(candidates) >= 100:
                return candidates
    return candidates
