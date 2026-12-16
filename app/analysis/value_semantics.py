"""Extract a small allow-listed business vocabulary from sampled text values.

Raw strings are never returned. Only recognized domain tokens and their counts
are emitted, which allows opaque columns to contribute semantic evidence safely.
"""
import re
from collections import Counter


VALUE_TERMS = {
    "sales": {"sale", "sales", "sold", "invoice", "invoices", "فروش", "فروشی", "فاکتور"},
    "purchase": {"purchase", "purchases", "procurement", "buy", "bought", "خرید", "تدارکات"},
    "inventory": {"inventory", "stock", "warehouse", "onhand", "انبار", "موجودی", "رسید", "حواله"},
    "finance": {"finance", "financial", "ledger", "accounting", "حسابداری", "مالی", "دفتر"},
    "payment": {"payment", "paid", "receipt", "settlement", "پرداخت", "دریافت", "تسویه"},
    "customer": {"customer", "client", "buyer", "مشتری", "خریدار"},
    "supplier": {"supplier", "vendor", "provider", "فروشنده", "تامین", "تأمین"},
    "product": {"product", "item", "material", "goods", "کالا", "محصول", "اقلام", "جنس"},
    "document": {"document", "voucher", "order", "سند", "سفارش", "حواله"},
    "status": {"approved", "approval", "posted", "draft", "cancelled", "confirmed",
               "تایید", "تأیید", "تصویب", "قطعی", "ابطال", "پیش‌نویس"},
}


def extract_value_semantics(values, max_terms=20):
    """Return only recognized domain terms; never return source text."""
    vocabulary = {
        token: role for role, terms in VALUE_TERMS.items() for token in terms
    }
    counts = Counter()
    matched_samples = Counter()
    for value in values or []:
        if value is None:
            continue
        text = str(value).replace("ي", "ی").replace("ك", "ک").casefold()
        tokens = set(re.findall(r"[\w]+", text))
        matched = tokens & vocabulary.keys()
        if matched:
            matched_samples.update({vocabulary[token] for token in matched})
            counts.update(matched)

    roles = sorted(matched_samples)
    terms_by_role = {
        role: sorted(token for token, count in counts.most_common(max_terms)
                     if vocabulary[token] == role)
        for role in roles
    }
    return {
        "concepts": roles,
        "matched_terms": terms_by_role,
        "matched_sample_count": sum(matched_samples.values()),
    }
