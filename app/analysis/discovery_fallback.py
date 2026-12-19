"""Deterministic fallback for business-table discovery when the LLM abstains.

Candidates are derived exclusively from catalog-backed profile evidence. This
module does not infer table identities or mark business meaning as confirmed.
"""

CONCEPT_TERMS = {
    "sales": ("فروش", "فاکتور", "سفارش فروش", "sales", "sale", "invoice"),
    "purchase": ("خرید", "تدارکات", "purchase", "procurement"),
    "inventory": ("انبار", "موجودی", "گردش کالا", "inventory", "stock"),
    "finance": ("مالی", "حسابداری", "دفتر", "finance", "ledger", "accounting"),
}


def build_discovery_fallback(question, concept_evidence, limit=10):
    """Build bounded table candidates for a recognized concept using deterministic evidence."""
    if limit < 1:
        raise ValueError("limit must be positive")
    normalized = str(question or "").replace("ي", "ی").replace("ك", "ک").casefold()
    requested = [
        concept for concept, terms in CONCEPT_TERMS.items()
        if any(term in normalized for term in terms)
    ]
    concepts = (concept_evidence or {}).get("concepts", {})
    for concept in requested:
        candidates = concepts.get(concept, [])
        valid = [
            item for item in candidates
            if isinstance(item, dict) and item.get("table_id")
        ]
        valid.sort(
            key=lambda item: (
                int(item.get("score") or 0),
                str(item.get("confidence") or "") == "medium",
                str(item.get("table_id")),
            ),
            reverse=True,
        )
        if valid:
            return {
                "role": concept,
                "tables": [
                    {
                        "table_id": item["table_id"],
                        "reason": "نامزد قطعی‌سازی‌نشده بر پایه نام شیء و نقش ستون‌های معنایی",
                        "confidence": item.get("confidence", "low"),
                        "evidence": item.get("evidence", []),
                    }
                    for item in valid[:limit]
                ],
                "evidence": "نامزدها با تحلیل قطعی metadata و نقش ستون‌ها استخراج شدند؛ اعتبارسنجی زنده لازم است.",
                "uncertainty": "این فهرست فرضیه است و تا بررسی زنده و قواعد تجاری تأییدشده محسوب نمی‌شود.",
                "discovery_source": "deterministic_catalog_profile_fallback",
            }
    return None
