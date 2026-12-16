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
}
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


def _table_signals(table):
    table_tokens = _tokens(" ".join(table.get("semantic_tokens", [])))
    table_tokens |= _tokens(table.get("table"))
    columns = table.get("columns", [])
    column_roles = set()
    for column in columns:
        column_roles.update(column.get("semantic_roles", []))
    fk_count = int(table.get("relationship_count") or 0)
    return table_tokens, column_roles, fk_count


def discover_business_concepts(profile, snapshot=None, candidate_ids=None):
    """Return explainable business-role hypotheses and header/detail candidates."""
    profile = profile if isinstance(profile, dict) else {}
    allowed_ids = {str(value) for value in candidate_ids} if candidate_ids is not None else None
    tables = [item for item in profile.get("tables", []) if isinstance(item, dict)]
    identities = profile.get("table_identity_map", {})
    hypotheses = []
    features_by_id = {}

    for table in tables:
        table_id = str(table.get("table_id") or "")
        tokens, column_roles, fk_count = _table_signals(table)
        role_scores = {}
        role_evidence = {}
        for role, terms in ROLE_TERMS.items():
            name_hits = sorted(tokens & terms)
            column_hits = sorted(column_roles & ROLE_COLUMNS.get(role, set()))
            score = len(name_hits) * 2 + len(column_hits) * 3
            evidence = []
            if name_hits:
                evidence.append({"kind": "object_name_tokens", "matches": name_hits})
            if column_hits:
                evidence.append({"kind": "semantic_column_roles", "matches": column_hits})
            if fk_count:
                evidence.append({"kind": "foreign_key_degree", "count": fk_count})
                score += min(fk_count, 3)
            # FK degree is supporting structure, not proof of a business role.
            independent_families = int(bool(name_hits)) + int(bool(column_hits))
            if score >= 3 and independent_families >= 2:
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

    concepts = defaultdict(list)
    for item in hypotheses:
        concepts[item["concept"]].append(item)
    from app.analysis.document_lifecycle import discover_document_lifecycle

    lifecycle = discover_document_lifecycle(profile, snapshot)
    return {
        "method": "catalog_names_semantic_column_roles_and_foreign_key_evidence_v1",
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
