"""Evidence-based business concept discovery from catalog and bounded profiles.

This module produces hypotheses only. It never treats a table/column name or an
unconstrained column match as proof of business meaning or a join.
"""
import re
from collections import defaultdict


ROLE_TERMS = {
    "sales": {"sales", "sale", "invoice", "invoices", "order", "orders", "فروش", "فاکتور", "فاکتورها", "فروشی"},
    "purchase": {"purchase", "purchases", "procurement", "buy", "خرید", "خریدها", "تدارکات"},
    "inventory": {"inventory", "stock", "warehouse", "onhand", "انبار", "موجودی", "گردش", "رسید", "حواله"},
    "finance": {"finance", "financial", "ledger", "account", "accounts", "payment", "journal", "مالی", "حسابداری", "دفتر", "پرداخت", "دریافت"},
    "customer": {"customer", "client", "buyer", "مشتری", "خریدار"},
    "supplier": {"supplier", "vendor", "provider", "فروشنده", "تامین", "تأمین"},
    "product": {"product", "item", "material", "goods", "کالا", "محصول", "اقلام", "جنس"},
    "document": {"document", "voucher", "order", "سند", "سفارش", "حواله"},
}
ROLE_VALUE_TERMS = {
    "sales": {"sales"},
    "purchase": {"purchase"},
    "inventory": {"inventory"},
    "finance": {"finance", "payment"},
    "customer": {"customer"},
    "supplier": {"supplier"},
    "product": {"product"},
    "document": {"document"},
}

DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time"}
NUMERIC_TYPES = {"tinyint", "smallint", "int", "bigint", "decimal", "numeric",
                 "money", "smallmoney", "float", "real"}
TEXT_TYPES = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}

ROLE_COLUMNS = {
    "sales": {"document", "amount", "date", "customer", "product"},
    "purchase": {"document", "amount", "date", "supplier", "product"},
    "inventory": {"product", "quantity", "warehouse", "date"},
    "finance": {"document", "amount", "date", "status"},
    "document": {"document"},
    "amount": {"amount"},
    "quantity": {"quantity"},
    "date": {"date"},
    "customer": {"customer"},
    "supplier": {"supplier"},
    "product": {"product"},
    "warehouse": {"warehouse"},
    "status": {"status"},
}


def _tokens(value):
    raw = str(value or "").replace("ي", "ی").replace("ك", "ک")
    raw = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", raw)
    return set(re.findall(r"[\w]+", raw.casefold()))


def _table_signals(table, data_link_count=0):
    table_tokens = _tokens(" ".join(table.get("semantic_tokens", [])))
    table_tokens |= _tokens(table.get("table"))
    columns = table.get("columns", [])
    column_roles = set()
    value_roles = set()
    date_count = numeric_count = text_count = 0
    high_cardinality = False
    for column in columns:
        column_roles.update(column.get("semantic_roles", []))
        value_roles.update(
            (column.get("sample_value_semantics") or {}).get("concepts", [])
        )
        data_type = str(column.get("data_type") or "").casefold()
        date_count += int(data_type in DATE_TYPES)
        numeric_count += int(data_type in NUMERIC_TYPES)
        text_count += int(data_type in TEXT_TYPES)
        high_cardinality = high_cardinality or (
            (column.get("sample_distinct_ratio") or 0) >= 0.8
            and (column.get("sample_distinct_count") or 0) >= 3
        )
    fk_count = int(table.get("relationship_count") or 0)
    total_links = fk_count + int(data_link_count or 0)
    shape_families = set()
    if date_count and numeric_count and total_links:
        shape_families.add("transactional_data_shape")
    if high_cardinality and text_count and total_links:
        shape_families.add("referenced_entity_shape")
    if date_count and numeric_count and total_links >= 2:
        shape_families.add("multi_relation_movement_shape")
    return table_tokens, column_roles, fk_count, value_roles, total_links, shape_families

def discover_business_concepts(profile, snapshot=None, candidate_ids=None):
    """Return explainable business-role hypotheses and header/detail candidates."""
    profile = profile if isinstance(profile, dict) else {}
    allowed_ids = {str(value) for value in candidate_ids} if candidate_ids is not None else None
    tables = [item for item in profile.get("tables", []) if isinstance(item, dict)]
    identities = profile.get("table_identity_map", {})
    data_link_counts = defaultdict(int)
    for link in (profile.get("data_relationships") or {}).get("relationships", []):
        data_link_counts[str(link.get("from_table_id"))] += 1
        data_link_counts[str(link.get("to_table_id"))] += 1

    hypotheses = []
    features_by_id = {}

    for table in tables:
        table_id = str(table.get("table_id") or "")
        tokens, column_roles, fk_count, value_roles, total_links, shape_families = (
            _table_signals(table, data_link_counts.get(table_id, 0))
        )
        role_scores = {}
        role_evidence = {}
        for role, terms in ROLE_TERMS.items():
            name_hits = sorted(tokens & terms)
            column_hits = sorted(column_roles & ROLE_COLUMNS.get(role, set()))
            value_hits = sorted(value_roles & ROLE_VALUE_TERMS.get(role, set()))
            structural_hits = sorted(shape_families & (
                {"transactional_data_shape", "multi_relation_movement_shape"}
                if role in {"sales", "purchase", "inventory", "finance", "document"}
                else {"referenced_entity_shape"} if role in {"customer", "supplier", "product"}
                else set()
            ))
            score = (
                len(name_hits) * 2 + len(column_hits) * 3
                + len(value_hits) * 4 + len(structural_hits) * 3
                + min(total_links, 3)
            )
            evidence = []
            if name_hits:
                evidence.append({"kind": "object_name_tokens", "matches": name_hits})
            if column_hits:
                evidence.append({"kind": "semantic_column_roles", "matches": column_hits})
            if value_hits:
                evidence.append({
                    "kind": "sampled_value_semantics",
                    "matches": value_hits,
                    "matched_terms": {
                        column.get("column"): (
                            column.get("sample_value_semantics") or {}
                        ).get("matched_terms", {}).get(role, [])
                        for column in table.get("columns", [])
                        if role in (column.get("sample_value_semantics") or {}).get("concepts", [])
                    },
                })
            if structural_hits:
                evidence.append({
                    "kind": "data_shape_and_relationships",
                    "matches": structural_hits,
                    "relationship_count": total_links,
                })
            if fk_count:
                evidence.append({"kind": "foreign_key_degree", "count": fk_count})
            if data_link_counts.get(table_id):
                evidence.append({
                    "kind": "sampled_value_relationship_degree",
                    "count": data_link_counts[table_id],
                })
            independent_families = sum(bool(value) for value in (
                name_hits, column_hits, value_hits, structural_hits
            ))
            # Generic date/number/relationship shape is not enough to distinguish
            # sales, purchases, inventory or finance. Require a role-specific clue.
            role_specific_evidence = {
                "sales": bool(name_hits or value_hits or
                              {"customer", "product"} <= column_roles),
                "purchase": bool(name_hits or value_hits or
                                 {"supplier", "product"} <= column_roles),
                "inventory": bool(name_hits or value_hits or
                                  ("warehouse" in column_roles
                                   and bool(column_roles & {"product", "quantity"}))),
                "finance": bool(name_hits or value_hits or
                                {"document", "status"} <= column_roles),
                "document": bool(name_hits or value_hits or "document" in column_roles),
                "customer": bool(name_hits or value_hits or "customer" in column_roles),
                "supplier": bool(name_hits or value_hits or "supplier" in column_roles),
                "product": bool(name_hits or value_hits or "product" in column_roles),
            }.get(role, False)
            if score >= 3 and independent_families >= 2 and role_specific_evidence:
                role_scores[role] = score
                role_evidence[role] = evidence

        features_by_id[table_id] = {
            "tokens": tokens, "column_roles": column_roles,
            "scores": role_scores, "evidence": role_evidence,
        }
        if allowed_ids is not None and table_id not in allowed_ids:
            continue
        identity = identities.get(table_id, {})
        for role, score in sorted(role_scores.items(), key=lambda pair: pair[1], reverse=True):
            hypotheses.append({
                "concept": role,
                "table_id": table_id,
                "schema": identity.get("schema") or table.get("schema"),
                "table": identity.get("table") or table.get("table"),
                "score": score,
                "confidence": "medium" if score >= 6 else "low",
                "evidence": role_evidence[role],
                "validated": False,
            })

    # Header/detail is a structural hypothesis only when an actual FK connects
    # a document-like parent with a product/quantity/amount-like child.
    header_detail = []
    catalog = (snapshot or {}).get("catalog", {})
    for fk in catalog.get("foreign_keys", []):
        parent_key = (
            str(fk.get("parent_schema") or "").casefold(),
            str(fk.get("parent_table") or "").casefold(),
        )
        target_key = (
            str(fk.get("referenced_schema") or "").casefold(),
            str(fk.get("referenced_table") or "").casefold(),
        )
        parent_id = next((tid for tid, identity in identities.items()
                          if (str(identity.get("schema") or "").casefold(),
                              str(identity.get("table") or "").casefold()) == parent_key), None)
        child_id = next((tid for tid, identity in identities.items()
                         if (str(identity.get("schema") or "").casefold(),
                             str(identity.get("table") or "").casefold()) == target_key), None)
        # SQL Server FK parent is the referencing/detail side; referenced is
        # typically the header/master side. Evaluate both orientations explicitly.
        pairs = ((child_id, parent_id), (parent_id, child_id))
        for detail_id, header_id in pairs:
            detail = features_by_id.get(str(detail_id), {})
            header = features_by_id.get(str(header_id), {})
            if ("document" in header.get("column_roles", set()) and
                    header.get("column_roles", set()) & {"date", "customer", "supplier"} and
                    detail.get("column_roles", set()) & {"product", "quantity", "amount"}):
                header_identity = identities.get(str(header_id), {})
                detail_identity = identities.get(str(detail_id), {})
                item = {
                    "header_table_id": str(header_id),
                    "detail_table_id": str(detail_id),
                    "header": header_identity,
                    "detail": detail_identity,
                    "foreign_key": fk.get("foreign_key_name"),
                    "evidence": "catalog_foreign_key_plus_document_and_line_measure_roles",
                    "confidence": "medium",
                    "validated": False,
                }
                if item not in header_detail:
                    header_detail.append(item)

    from app.analysis.evidence_confidence import assess_evidence_confidence

    for item in hypotheses:
        table = next(
            (value for value in tables
             if str(value.get("table_id") or "") == item["table_id"]),
            {},
        )
        assessment = assess_evidence_confidence(
            item.get("evidence"),
            sampled_rows=table.get("sampled_rows", 0),
            validated=bool(item.get("validated")),
        )
        item["confidence"] = assessment["level"]
        item["confidence_score"] = assessment["score"]
        item["confidence_assessment"] = assessment

    concepts = defaultdict(list)
    for item in hypotheses:
        concepts[item["concept"]].append(item)
    from app.analysis.document_lifecycle import discover_document_lifecycle

    lifecycle = discover_document_lifecycle(profile, snapshot)
    return {
        "method": "multi_family_catalog_sample_values_and_relationship_evidence_v2",
        "hypotheses": hypotheses,
        "concepts": {key: value for key, value in sorted(concepts.items())},
        "header_detail_candidates": header_detail,
        "document_lifecycle": lifecycle,
        "hypothesis_count": len(hypotheses),
        "validated_concept_count": 0,
        "limitations": [
            "These are hypotheses from metadata and bounded aggregate profiles, not verified business rules.",
            "A concept is not confirmed by a name match alone; each candidate carries its evidence families.",
            "Header/detail orientation is provisional even when an actual foreign key exists.",
            "Validation against read-only business queries and user-confirmed examples is still required.",
        ],
    }
