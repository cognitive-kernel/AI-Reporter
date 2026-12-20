"""Name-independent structural hypotheses from SQL Server relationships.

Only catalog topology and generic profile measurements are used. This module
does not assign business meanings such as history, lookup, document, or detail.
"""
from collections import defaultdict


def discover_structural_roles(profile, snapshot=None, candidate_ids=None):
    """Infer generic relationship-topology candidates without semantic labels."""
    profile = profile if isinstance(profile, dict) else {}
    catalog = (snapshot or {}).get("catalog", {})
    identities = profile.get("table_identity_map", {})
    tables = [item for item in profile.get("tables", []) if isinstance(item, dict)]
    allowed = {str(value) for value in candidate_ids} if candidate_ids is not None else None
    by_identity = {
        (str(value.get("schema") or "").casefold(),
         str(value.get("table") or "").casefold()): str(table_id)
        for table_id, value in identities.items()
    }
    by_id = {str(item.get("table_id")): item for item in tables}
    outgoing = defaultdict(set)
    incoming = defaultdict(set)
    fk_columns = defaultdict(set)
    for fk in catalog.get("foreign_keys", []):
        child_key = (
            str(fk.get("parent_schema") or "").casefold(),
            str(fk.get("parent_table") or "").casefold(),
        )
        parent_key = (
            str(fk.get("referenced_schema") or "").casefold(),
            str(fk.get("referenced_table") or "").casefold(),
        )
        child_id = by_identity.get(child_key)
        parent_id = by_identity.get(parent_key)
        if not child_id or not parent_id:
            continue
        outgoing[child_id].add(parent_id)
        incoming[parent_id].add(child_id)
        if fk.get("parent_column"):
            fk_columns[child_id].add(str(fk["parent_column"]).casefold())

    hypotheses = []
    for table_id, table in by_id.items():
        if allowed is not None and table_id not in allowed:
            continue
        targets = outgoing.get(table_id, set())
        sources = incoming.get(table_id, set())
        columns = [item for item in table.get("columns", []) if isinstance(item, dict)]
        if len(targets) >= 2 and len(columns) <= len(fk_columns[table_id]) + 4:
            hypotheses.append({
                "table_id": table_id,
                "schema": table.get("schema"),
                "table": table.get("table"),
                "role": "multi_reference_compact_structure_candidate",
                "confidence": "low",
                "evidence": [
                    {"kind": "distinct_foreign_key_target_count", "count": len(targets)},
                    {"kind": "foreign_key_column_count", "count": len(fk_columns[table_id])},
                    {"kind": "profiled_column_count", "count": len(columns)},
                ],
                "validated": False,
            })
        if targets or sources:
            hypotheses.append({
                "table_id": table_id,
                "schema": table.get("schema"),
                "table": table.get("table"),
                "role": "connected_relational_object_candidate",
                "confidence": "low",
                "evidence": [
                    {"kind": "outgoing_reference_count", "count": len(targets)},
                    {"kind": "incoming_reference_count", "count": len(sources)},
                ],
                "validated": False,
            })

    from app.analysis.data_shape_roles import discover_data_shape_roles
    data_shape = discover_data_shape_roles(profile, candidate_ids)
    hypotheses.extend(data_shape.get("hypotheses", []))
    return {
        "method": "catalog_topology_and_name_independent_data_shape_v3",
        "hypotheses": hypotheses,
        "data_shape_method": data_shape.get("method"),
        "data_shape_hypothesis_count": data_shape.get("hypothesis_count", 0),
        "hypothesis_count": len(hypotheses),
        "validated_count": 0,
        "limitations": [
            "Structural candidates do not identify a business domain or business meaning.",
            "Foreign keys prove declared references, not operational semantics.",
            "A compact multi-reference object is not automatically a junction or detail table.",
        ],
    }
