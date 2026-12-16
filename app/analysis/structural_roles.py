"""Conservative structural-role hypotheses for SQL Server tables.

The output is evidence-bearing metadata only. It never proves business meaning.
"""
import re
from collections import defaultdict


ROLE_NAME_TERMS = {
    "history_or_audit": {
        "history", "historical", "audit", "log", "archive", "event", "change",
        "تاریخچه", "سابقه", "لاگ", "رویداد", "تغییرات", "بایگانی",
    },
    "reference": {
        "ref", "reference", "lookup", "type", "status", "category", "class",
        "code", "unit", "مرجع", "نوع", "وضعیت", "دسته", "گروه", "واحد", "کد",
    },
}


def _tokens(value):
    value = str(value or "").replace("ي", "ی").replace("ك", "ک")
    value = value.replace("_", " ")
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", value)
    return set(re.findall(r"[\w]+", value.casefold()))


def discover_structural_roles(profile, snapshot=None, candidate_ids=None):
    """Infer low-confidence history, lookup, junction and detail table candidates."""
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
    outgoing = defaultdict(list)
    incoming = defaultdict(list)
    fk_columns = defaultdict(set)
    fk_targets = defaultdict(set)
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
        outgoing[child_id].append(parent_id)
        incoming[parent_id].append(child_id)
        if fk.get("parent_column"):
            fk_columns[child_id].add(str(fk["parent_column"]).casefold())
        fk_targets[child_id].add(parent_id)

    hypotheses = []
    for table_id, table in by_id.items():
        identity = identities.get(table_id, {})
        table_name = str(identity.get("table") or table.get("table") or "")
        name_tokens = _tokens(table_name)
        columns = table.get("columns", [])
        column_roles = {
            role for column in columns
            for role in (column.get("semantic_roles") or [])
        }
        evidence = []

        history_hits = sorted(name_tokens & ROLE_NAME_TERMS["history_or_audit"])
        if history_hits and column_roles & {"date", "status"}:
            evidence.append({
                "role": "history_or_audit",
                "confidence": "low",
                "evidence": [
                    {"kind": "object_name_tokens", "matches": history_hits},
                    {"kind": "semantic_column_roles",
                     "matches": sorted(column_roles & {"date", "status"})},
                ],
            })

        reference_hits = sorted(name_tokens & ROLE_NAME_TERMS["reference"])
        if reference_hits and (
            "status" in column_roles or incoming.get(table_id)
        ):
            evidence.append({
                "role": "reference",
                "confidence": "low",
                "evidence": [
                    {"kind": "object_name_tokens", "matches": reference_hits},
                    {"kind": "reference_structure",
                     "incoming_foreign_key_count": len(incoming.get(table_id, [])),
                     "status_column_role": "status" in column_roles},
                ],
            })

        distinct_targets = fk_targets.get(table_id, set())
        fk_column_names = fk_columns.get(table_id, set())
        if (len(distinct_targets) >= 2 and len(fk_column_names) >= 2
                and len(columns) <= len(fk_column_names) + 4):
            evidence.append({
                "role": "junction",
                "confidence": "medium",
                "evidence": [
                    {"kind": "foreign_key_targets", "count": len(distinct_targets)},
                    {"kind": "foreign_key_columns", "matches": sorted(fk_column_names)},
                    {"kind": "compact_column_shape", "column_count": len(columns)},
                ],
            })

        for parent_id in outgoing.get(table_id, []):
            parent = by_id.get(parent_id, {})
            parent_roles = {
                role for column in parent.get("columns", [])
                for role in (column.get("semantic_roles") or [])
            }
            line_roles = column_roles & {"product", "quantity", "amount"}
            if "document" in parent_roles and line_roles:
                evidence.append({
                    "role": "detail",
                    "confidence": "medium",
                    "evidence": [
                        {"kind": "foreign_key_to_document_like_table",
                         "parent_table_id": parent_id},
                        {"kind": "line_measure_roles", "matches": sorted(line_roles)},
                    ],
                })
                break

        if allowed is not None and table_id not in allowed:
            continue
        for item in evidence:
            hypotheses.append({
                "table_id": table_id,
                "schema": identity.get("schema") or table.get("schema"),
                "table": table_name,
                **item,
                "validated": False,
            })

    # Add a separate name-independent signal family. It intentionally produces
    # only generic structural candidates, never a sales/purchase business claim.
    from app.analysis.data_shape_roles import discover_data_shape_roles

    data_shape = discover_data_shape_roles(profile, candidate_ids)
    hypotheses.extend(data_shape.get("hypotheses", []))

    return {
        "method": "catalog_fk_semantic_columns_and_sampled_data_shape_v2",
        "hypotheses": hypotheses,
        "data_shape_method": data_shape.get("method"),
        "data_shape_hypothesis_count": data_shape.get("hypothesis_count", 0),
        "hypothesis_count": len(hypotheses),
        "validated_count": 0,
        "limitations": [
            "Structural labels are hypotheses, not confirmed business meanings.",
            "Dynamic behavior and application-specific lifecycle rules are not inferred.",
            "Foreign keys prove declared references, not that a table is operationally active.",
        ],
    }
