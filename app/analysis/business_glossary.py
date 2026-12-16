"""Build an evidence-linked Persian/English business glossary from catalog hypotheses."""
from collections import defaultdict


CONCEPT_TERMS = {
    "sales": {
        "fa": ["فروش", "فاکتور", "صورت‌حساب", "سفارش فروش"],
        "en": ["sales", "invoice", "billing", "sales order"],
    },
    "purchase": {
        "fa": ["خرید", "تدارکات", "سفارش خرید"],
        "en": ["purchase", "procurement", "purchase order"],
    },
    "inventory": {
        "fa": ["انبار", "موجودی", "گردش کالا", "رسید", "حواله"],
        "en": ["inventory", "stock", "warehouse", "goods movement"],
    },
    "finance": {
        "fa": ["مالی", "حسابداری", "دفتر کل", "پرداخت", "دریافت"],
        "en": ["finance", "accounting", "general ledger", "payment", "receipt"],
    },
    "customer": {
        "fa": ["مشتری", "خریدار"],
        "en": ["customer", "client", "buyer"],
    },
    "supplier": {
        "fa": ["تأمین‌کننده", "فروشنده", "تدارک‌کننده"],
        "en": ["supplier", "vendor", "provider"],
    },
    "product": {
        "fa": ["کالا", "محصول", "مواد", "اقلام"],
        "en": ["product", "item", "material", "goods"],
    },
}


def build_business_glossary(concept_evidence):
    """Return bilingual terms linked to table hypotheses and their evidence."""
    concepts = (concept_evidence or {}).get("concepts", {})
    entries = []
    for concept, candidates in sorted(concepts.items()):
        terms = CONCEPT_TERMS.get(concept)
        if not terms:
            continue
        objects = []
        for candidate in candidates:
            objects.append({
                "schema": candidate.get("schema"),
                "table": candidate.get("table"),
                "table_id": candidate.get("table_id"),
                "confidence": candidate.get("confidence", "low"),
                "evidence": candidate.get("evidence", []),
                "validated": False,
            })
        if objects:
            entries.append({
                "concept": concept,
                "terms": {"fa": list(terms["fa"]), "en": list(terms["en"])},
                "objects": objects,
                "validated": False,
                "status": "hypothesis",
            })

    return {
        "version": "1.0",
        "entries": entries,
        "entry_count": len(entries),
        "object_count": sum(len(item["objects"]) for item in entries),
        "limitations": [
            "Bilingual terms are a general lexicon linked to database-specific hypotheses.",
            "Terms and object mappings are not confirmed until validated against live business queries.",
        ],
    }
