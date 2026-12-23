"""Semantic evidence validation and bounded discovery prompt shaping."""
# ruff: noqa: F401
import json
import re
from typing import Any

from app.services.errors import AssistantError
from app.analysis.data_profiler import DataProfiler


class DiscoveryEvidenceEngine:
    @staticmethod
    def _validate_business_concept_hypotheses(connection, analysis, profile, snapshot, timeout=30):
        """Live-check row presence and semantic-column coverage for discovered hypotheses."""
        from collections import defaultdict
        from app.analysis.business_concept_validator import validate_business_concept_candidates

        analysis = analysis if isinstance(analysis, dict) else {}
        evidence = analysis.get("business_concept_evidence") or {}
        hypotheses = evidence.get("hypotheses", [])
        live_table_ids = {
            str(item.get("table_id"))
            for item in analysis.get("tables", [])
            if isinstance(item, dict)
            and item.get("table_id")
            and item.get("validation") == "live_row_count_checked"
        }
        candidates = defaultdict(list)
        for item in hypotheses:
            if not isinstance(item, dict):
                continue
            concept = str(item.get("concept") or "")
            table_id = str(item.get("table_id") or "")
            if concept and table_id in live_table_ids:
                candidates[concept].append({
                    "table_id": table_id,
                    "column_ids": item.get("referenced_column_ids", []),
                    "validation_plan": item.get("validation_plan", {}),
                })

        if not candidates:
            analysis["business_concept_live_validation"] = {
                "method": "business_concept_read_only_aggregate_validation_v1",
                "candidate_count": 0,
                "validated_concept_count": 0,
                "results": [],
                "raw_values_disclosed": False,
            }
            return analysis

        try:
            validation = validate_business_concept_candidates(
                connection, {"concepts": dict(candidates)}, profile, snapshot,
                timeout=timeout, max_candidates=50,
            )
        except Exception as exc:
            analysis["business_concept_live_validation"] = {
                "method": "business_concept_read_only_aggregate_validation_v1",
                "candidate_count": sum(len(items) for items in candidates.values()),
                "validated_concept_count": 0,
                "results": [],
                "status": "validation_unavailable",
                "error_type": type(exc).__name__,
                "raw_values_disclosed": False,
            }
            return analysis
        analysis["business_concept_live_validation"] = validation
        by_identity = {
            (str(item.get("concept") or ""), str(item.get("table_id") or "")): item
            for item in validation.get("results", [])
        }
        for hypothesis in hypotheses:
            if not isinstance(hypothesis, dict):
                continue
            result = by_identity.get((
                str(hypothesis.get("concept") or ""),
                str(hypothesis.get("table_id") or ""),
            ))
            if result:
                hypothesis["live_data_validation"] = {
                    "status": result.get("status"),
                    "row_count": result.get("row_count"),
                    "column_evidence": result.get("column_evidence", []),
                    "hypothesis_test_status": result.get("hypothesis_test_status"),
                    "supporting_evidence": result.get("supporting_evidence", []),
                    "contradicting_evidence": result.get("contradicting_evidence", []),
                    "unresolved_checks": result.get("unresolved_checks", []),
                    "validation_scope": result.get("validation_scope"),
                    "validated_business_meaning": False,
                }
        return analysis

    @staticmethod
    def _attach_relationship_evidence(analysis, profile, snapshot, connection=None, timeout=30):
        from app.services.discovery_evidence import attach_relationship_evidence

        return attach_relationship_evidence(
            analysis, profile, snapshot, connection=connection, timeout=timeout
        )

    @staticmethod
    def _build_discovery_query_evidence(analysis, profile, snapshot):
        """Create a compact, non-sensitive evidence package for a second SQL-planning pass."""
        analysis = analysis if isinstance(analysis, dict) else {}
        profile = profile if isinstance(profile, dict) else {}
        catalog = (snapshot or {}).get("catalog", {})
        live_results = ((snapshot or {}).get("module_live_validation") or {}).get("results", [])
        live_validation = {
            (str(item.get("schema") or "").casefold(),
             str(item.get("name") or "").casefold()): {
                "status": item.get("status"),
                "method": item.get("method"),
                "error_type": item.get("error_type"),
            }
            for item in live_results if isinstance(item, dict)
        }
        identities = profile.get("table_identity_map", {})
        profiles = {
            str(item.get("table_id")): item
            for item in profile.get("tables", [])
            if isinstance(item, dict) and item.get("table_id")
        }
        validated = {
            str(item.get("table_id")): item
            for item in analysis.get("tables", [])
            if isinstance(item, dict)
            and item.get("table_id")
            and item.get("validation") == "live_row_count_checked"
        }
        included_ids = set(validated)
        declared_edges = []
        identity_to_id = {
            (str(value.get("schema") or "").casefold(),
             str(value.get("table") or "").casefold()): str(table_id)
            for table_id, value in identities.items()
            if isinstance(value, dict)
        }
        for fk in catalog.get("foreign_keys", []):
            parent_id = identity_to_id.get((
                str(fk.get("parent_schema") or "").casefold(),
                str(fk.get("parent_table") or "").casefold(),
            ))
            referenced_id = identity_to_id.get((
                str(fk.get("referenced_schema") or "").casefold(),
                str(fk.get("referenced_table") or "").casefold(),
            ))
            if parent_id in included_ids or referenced_id in included_ids:
                if parent_id:
                    included_ids.add(parent_id)
                if referenced_id:
                    included_ids.add(referenced_id)
                declared_edges.append({
                    key: fk.get(key) for key in (
                        "parent_schema", "parent_table", "parent_column",
                        "referenced_schema", "referenced_table",
                        "referenced_column", "foreign_key_name", "constraint_column_id",
                        "is_disabled", "is_not_trusted",
                    ) if fk.get(key) is not None
                })

        tables = []
        for table_id in sorted(included_ids):
            table_profile = profiles.get(table_id)
            identity = identities.get(table_id) or {}
            if not table_profile or not identity.get("schema") or not identity.get("table"):
                continue
            candidate = validated.get(table_id)
            columns = []
            for column in table_profile.get("columns", []):
                if not isinstance(column, dict) or not column.get("column"):
                    continue
                columns.append({
                    key: column.get(key)
                    for key in (
                        "column", "data_type", "is_nullable",
                        "sample_value_kinds",
                        "sample_value_semantics", "sample_distinct_count",
                        "sample_distinct_ratio",
                    ) if column.get(key) is not None
                })
            tables.append({
                "table_id": table_id,
                "schema": identity["schema"],
                "table": identity["table"],
                "validation": (
                    "live_row_count_checked"
                    if candidate else "catalog_declared_fk_neighbor"
                ),
                "row_count": (
                    (candidate.get("evidence") or {}).get("row_count")
                    if candidate else None
                ),
                "columns": columns,
            })

        relationships = []
        relationship_evidence = analysis.get("relationship_evidence") or {}
        for edge in relationship_evidence.get("direct_relationships", []):
            if not isinstance(edge, dict):
                continue
            if (
                str(edge.get("from_table_id")) in included_ids
                and str(edge.get("to_table_id")) in included_ids
            ):
                relationships.append({
                    key: edge.get(key)
                    for key in (
                        "from_table_id", "to_table_id", "evidence_type",
                        "verified", "confidence", "validation_status",
                        "foreign_key", "from_table", "to_table",
                    ) if edge.get(key) is not None
                })
        sampled_hypotheses = []
        for edge in (profile.get("data_relationships") or {}).get("relationships", []):
            if not isinstance(edge, dict):
                continue
            if (
                str(edge.get("from_table_id")) in included_ids
                and str(edge.get("to_table_id")) in included_ids
            ):
                sampled_hypotheses.append({
                    key: edge.get(key)
                    for key in (
                        "from_table_id", "to_table_id", "from_table", "to_table",
                        "confidence", "validation_status", "verified",
                        "shared_distinct_value_count", "smaller_sample_coverage",
                        "larger_sample_coverage", "validation", "validation_ambiguity",
                    ) if edge.get(key) is not None
                })

        # Static SQL module analysis can expose business formulas and joins that
        # are not represented by table metadata alone. Include only modules whose
        # parsed references intersect the already selected candidate tables.
        module_logic_evidence = []
        module_analysis = (snapshot or {}).get("module_analysis") or {}
        selected_identities = {
            (str(identities.get(table_id, {}).get("schema") or "").casefold(),
             str(identities.get(table_id, {}).get("table") or "").casefold())
            for table_id in included_ids
        }
        selected_schemas_by_name = {}
        for selected_schema, selected_name in selected_identities:
            selected_schemas_by_name.setdefault(selected_name, set()).add(selected_schema)
        for module in module_analysis.get("modules", []):
            if not isinstance(module, dict) or module.get("parse_status") != "parsed":
                continue
            referenced = set()
            for item in module.get("tables", []):
                if not isinstance(item, dict):
                    continue
                referenced_schema = str(item.get("schema") or "").casefold()
                referenced_name = str(item.get("name") or "").casefold()
                # Unqualified SQL references can be matched only when the
                # selected candidates contain that object name in one schema.
                if not referenced_schema:
                    matching_schemas = selected_schemas_by_name.get(referenced_name, set())
                    if len(matching_schemas) == 1:
                        referenced_schema = next(iter(matching_schemas))
                referenced.add((referenced_schema, referenced_name))
            dependencies = module.get("catalog_dependencies") or []
            dependency_refs = {
                (str(item.get("schema") or "").casefold(),
                 str(item.get("object") or "").casefold())
                for item in dependencies if isinstance(item, dict)
                and not item.get("database") and not item.get("server")
            }
            if not (referenced & selected_identities or dependency_refs & selected_identities):
                continue
            module_logic_evidence.append({
                key: module.get(key) for key in (
                    "schema", "name", "type_desc", "definition_status",
                    "parse_status", "statement_count", "select_count",
                    "join_count", "tables", "columns", "functions",
                ) if module.get(key) is not None
            } | {
                "projections": (module.get("projections") or [])[:40],
                "catalog_dependencies": dependencies[:40],
                "live_validation": live_validation.get(
                    (str(module.get("schema") or "").casefold(),
                     str(module.get("name") or "").casefold()),
                    {"status": "not_checked"},
                ),
                "evidence_status": "live_binding_check_is_not_business_semantic_validation",
            })
            if len(module_logic_evidence) >= 20:
                break

        return {
            "role_hypothesis": analysis.get("role"),
            "operation_hypothesis": analysis.get("operation"),
            "measures_hypothesis": analysis.get("measures", []),
            "dimensions_hypothesis": analysis.get("dimensions", []),
            "formula_components_hypothesis": analysis.get("formula_components", []),
            "ambiguities": analysis.get("ambiguities", []),
            "tables": tables,
            "declared_foreign_keys": declared_edges,
            "relationship_evidence": relationships,
            "sampled_relationship_hypotheses": sampled_hypotheses,
            "module_logic_evidence": module_logic_evidence,
            "module_logic_evidence_count": len(module_logic_evidence),
            "business_concept_live_validation": {
                "method": (
                    analysis.get("business_concept_live_validation") or {}
                ).get("method"),
                "results": [
                    {
                        key: item.get(key)
                        for key in (
                            "concept", "table_id", "schema", "table", "status",
                            "row_count", "column_evidence", "hypothesis_test_status",
                            "supporting_evidence", "contradicting_evidence",
                            "unresolved_checks", "validation_plan_check_count",
                            "validation_scope", "validated", "reason",
                        )
                        if item.get(key) is not None
                    }
                    for item in (
                        (analysis.get("business_concept_live_validation") or {}).get(
                            "results", []
                        )
                    )
                    if isinstance(item, dict)
                    and str(item.get("table_id") or "") in included_ids
                ][:50],
                "business_meaning_validated": False,
                "raw_values_disclosed": False,
            },
            "module_logic_limitations": (
                module_analysis.get("limitations", [])
                if module_logic_evidence else []
            ),
            "business_meaning_validated": False,
            "raw_values_disclosed": False,
        }

    @staticmethod
    def _fit_discovery_prompt(prompt, max_chars=90000):
        # Compact every evidence family deterministically while preserving table
        # identity and valid JSON. Relationship hints were previously omitted
        # from the reduction loop and could alone exceed the entire budget.
        compact = json.loads(json.dumps(prompt, ensure_ascii=False, default=str))

        # Local ID-to-catalog mappings are required only when rebuilding SQL
        # after the model responds. They are not model evidence and can contain
        # one entry per database object, overwhelming the bounded prompt (and
        # needlessly exposing catalog identifiers to the model boundary).
        compact.pop("identity_mapping", None)

        def size():
            return len(json.dumps(compact, ensure_ascii=False, default=str))

        def trim_list(key, minimum=0):
            values = compact.get(key, [])
            if isinstance(values, list) and len(values) > minimum:
                compact[key] = values[:max(minimum, len(values) // 2)]
                return True
            return False

        while size() > max_chars:
            candidates = compact.get("candidates", [])
            changed = False

            # First reduce column payloads while preserving opaque IDs and data evidence.
            for item in candidates:
                columns = item.get("columns", []) if isinstance(item, dict) else []
                if len(columns) > 8:
                    item["columns"] = columns[:max(8, len(columns) // 2)]
                    changed = True
            if changed:
                continue

            # Relationship evidence is optional and may be much larger than the
            # table candidates. Reduce it before discarding candidate identities.
            for key, minimum in (
                ("prior_semantic_question_dictionary", 0),
                ("business_concept_hypotheses", 0),
                ("structural_role_hypotheses", 0),
                ("data_shape_hypotheses", 0),
                ("sampled_value_relationships", 0),
                ("unconstrained_relationships", 0),
                ("indirect_relationship_paths", 0),
                ("relationship_graph", 0),
            ):
                if trim_list(key, minimum):
                    changed = True
                    break
            if changed:
                continue

            if trim_list("candidates", 1):
                continue

            # Keep compact, useful column signatures for the remaining tables.
            for item in candidates:
                columns = item.get("columns", []) if isinstance(item, dict) else []
                if columns:
                    reduced_columns = [
                        {key: column.get(key) for key in
                         ("column_id", "data_type", "is_nullable", "is_identity",
                          "sample_value_kinds",
                          "sample_value_semantics", "sample_distinct_count",
                          "sample_distinct_ratio")
                         if key in column}
                        for column in columns[:12] if isinstance(column, dict)
                    ]
                    if reduced_columns != columns:
                        item["columns"] = reduced_columns
                        changed = True
            if changed and size() <= max_chars:
                break
            if changed:
                continue

            # Drop nonessential per-table profiling details, retaining identity.
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                for key in ("columns", "sampled_rows", "approximate_row_count",
                            "sample_statistics", "semantic_tokens",
                            "relationship_count", "description"):
                    item.pop(key, None)
            compact["relationship_graph"] = [
                {"from_table_id": edge.get("from_table_id"),
                 "to_table_id": edge.get("to_table_id")}
                for edge in compact.get("relationship_graph", [])
                if isinstance(edge, dict)
            ]
            compact["indirect_relationship_paths"] = [
                {"table_ids": path.get("table_ids"),
                 "hop_count": path.get("hop_count"),
                 "evidence_type": path.get("evidence_type")}
                for path in compact.get("indirect_relationship_paths", [])
                if isinstance(path, dict)
            ]
            compact.pop("unconstrained_relationships", None)
            compact.pop("sampled_value_relationships", None)
            compact.pop("business_concept_hypotheses", None)
            compact.pop("structural_role_hypotheses", None)
            compact.pop("data_shape_hypotheses", None)
            compact.pop("search_scope", None)
            compact.pop("analysis_method", None)
            compact.pop("relationship_path_limits", None)
            compact.pop("instructions", None)
            if size() <= max_chars:
                break

            # If even the minimum evidence is too large, progressively retain
            # fewer candidate identities rather than failing on optional data.
            if trim_list("candidates", 1):
                continue
            if size() > max_chars:
                raise AssistantError(
                    "Discovery question and minimum table identities exceed "
                    "the configured prompt budget"
                )

        return json.dumps(compact, ensure_ascii=False, default=str)

    @staticmethod
    def _parse_discovery(raw):
        text = raw.strip()
        import re
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
        if text.startswith(chr(96) * 3):
            text = text.split("\n", 1)[-1].rsplit(chr(96) * 3, 1)[0].strip()
        start = text.find("{")
        if start < 0:
            raise AssistantError("Model did not return a JSON object")
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise AssistantError("Model did not return valid JSON") from exc
        if not isinstance(value, dict):
            raise AssistantError("Model discovery response has an invalid structure")
        return value

    @staticmethod
    def _format_discovery_answer(analysis, profile):
        from app.services.discovery_presenter import format_discovery_answer

        return format_discovery_answer(analysis, profile)




