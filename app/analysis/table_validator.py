import re

from app.sqlserver.query import execute_select


ROLE_SIGNALS = {
    "sales": {
        "date": {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset"},
        "amount": {"fee", "amount", "price", "total", "net", "gross", "discount", "tax", "مبلغ", "قیمت", "جمع"},
        "quantity": {"quantity", "qty", "count", "تعداد", "مقدار"},
        "document": {"invoice", "document", "order", "factor", "فاکتور", "سند", "سفارش"},
        "product": {"product", "item", " کالا", "محصول", "کالا"},
    },
    "inventory": {
        "quantity": {"quantity", "qty", "stock", "balance", "onhand", "موجودی", "مانده", "تعداد"},
        "product": {"product", "item", "محصول", "کالا"},
        "warehouse": {"warehouse", "store", "location", "انبار", "محل"},
    },
    "purchase": {
        "date": {"date", "datetime", "datetime2", "smalldatetime"},
        "amount": {"fee", "amount", "price", "total", "مبلغ", "قیمت", "جمع"},
        "supplier": {"supplier", "vendor", "provider", "تامین", "تأمین", "فروشنده"},
        "document": {"purchase", "order", "invoice", "خرید", "سفارش", "فاکتور"},
    },
}


def _quote(value):
    return "[" + str(value).replace("]", "]]") + "]"


def _tokens(value):
    value = str(value).replace("ي", "ی").replace("ك", "ک")
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", value)
    return set(re.findall(r"[\w]+", value.casefold()))


def validate_discovery_candidates(connection, analysis, profile, snapshot, timeout=30):
    """Attach live, read-only SQL evidence to model-proposed table candidates."""
    identity_map = profile.get("table_identity_map", {})
    profile_by_id = {str(row.get("table_id")): row for row in profile.get("tables", [])}
    foreign_keys = snapshot.get("catalog", {}).get("foreign_keys", [])
    role = str(analysis.get("role") or "").casefold()
    signal_groups = ROLE_SIGNALS.get(role, ROLE_SIGNALS["sales"])
    validated = []
    rejected = []
    for candidate in analysis.get("tables", [])[:10]:
        if not isinstance(candidate, dict):
            continue
        table_id = str(candidate.get("table_id") or "")
        identity = identity_map.get(table_id)
        table_profile = profile_by_id.get(table_id)
        if not identity or not table_profile:
            rejected.append({"table_id": table_id, "reason": "unknown_table_id"})
            continue
        schema, table = identity.get("schema"), identity.get("table")
        if not schema or not table:
            rejected.append({"table_id": table_id, "reason": "missing_identity"})
            continue
        sql = f"SELECT COUNT_BIG(*) AS row_count FROM {_quote(schema)}.{_quote(table)}"
        try:
            result = execute_select(connection, sql, max_rows=1, timeout=timeout)
            row_count = int(result["rows"][0]["row_count"])
        except Exception as exc:
            rejected.append({"table_id": table_id, "reason": "live_query_failed",
                             "error": type(exc).__name__})
            continue

        columns = table_profile.get("columns", [])
        column_names = {str(col.get("column", "")).casefold() for col in columns}
        column_tokens = set()
        date_columns = []
        numeric_columns = []
        for col in columns:
            name = str(col.get("column", ""))
            tokens = _tokens(name)
            column_tokens.update(tokens)
            data_type = str(col.get("data_type") or "").casefold()
            if data_type in signal_groups.get("date", set()):
                date_columns.append(name)
            if data_type in {"tinyint", "smallint", "int", "bigint", "decimal",
                             "numeric", "money", "smallmoney", "float", "real"}:
                numeric_columns.append(name)

        matched_signals = []
        for group, terms in signal_groups.items():
            if group == "date" and date_columns:
                matched_signals.append(group)
            elif group == "amount" and any(_tokens(name) & terms for name in column_names):
                matched_signals.append(group)
            elif group not in {"date", "amount"} and column_tokens & terms:
                matched_signals.append(group)

        fk_count = sum(
            1 for fk in foreign_keys
            if str(fk.get("parent_schema") or "").casefold() == schema.casefold()
            and str(fk.get("parent_table") or "").casefold() == table.casefold()
            or str(fk.get("referenced_schema") or "").casefold() == schema.casefold()
            and str(fk.get("referenced_table") or "").casefold() == table.casefold()
        )
        evidence = {
            "row_count": row_count,
            "matched_signal_groups": matched_signals,
            "date_columns": date_columns[:10],
            "numeric_columns": numeric_columns[:10],
            "foreign_key_count": fk_count,
            "sampled_rows": table_profile.get("sampled_rows", 0),
            "profile_error": bool(table_profile.get("profiling_error")),
        }
        if row_count <= 0:
            rejected.append({"table_id": table_id, "reason": "empty_table",
                             "evidence": evidence})
            continue
        # Model confidence is not trusted. Confidence is recomputed from live evidence.
        signal_count = len(matched_signals)
        confidence = ("high" if signal_count >= 3 and fk_count > 0 and not evidence["profile_error"]
                      else "medium" if signal_count >= 2
                      else "low")
        validated.append({
            **candidate,
            "confidence": confidence,
            "validation": "live_sql_verified",
            "evidence": evidence,
        })

    result = dict(analysis)
    result["tables"] = validated
    result["rejected_candidates"] = rejected
    result["validation_method"] = "read_only_live_row_count_plus_catalog_and_profile_evidence"
    if not validated:
        result["role"] = "unknown"
        result["uncertainty"] = (
            "هیچ نامزدی با شمارش زنده SQL و شواهد ساختاری/داده‌ای تأیید نشد."
        )
    return result
