"""Independent discovery response formatting implementation."""

def format_discovery_answer(analysis, profile):
    tables = analysis.get("tables") if isinstance(analysis.get("tables"), list) else []
    concept_evidence = analysis.get("business_concept_evidence") or {}
    lifecycle = concept_evidence.get("document_lifecycle") or {}
    has_lifecycle_candidates = bool(lifecycle.get("candidates"))
    if analysis.get("role") == "unknown" or (not tables and not has_lifecycle_candidates):
        return "با شواهد نمایه کامل دیتابیس نمی‌توان نقش جدول درخواستی را با اطمینان تعیین کرد. " + str(analysis.get("uncertainty") or analysis.get("evidence") or "شواهد کافی وجود ندارد.")
    lines = ["نتیجه جست‌وجو و تحلیل نمایه کامل دیتابیس:"]
    identity_map = profile.get("table_identity_map", {})
    concept_labels = {
        "sales": "فروش", "purchase": "خرید", "inventory": "انبار و موجودی",
        "finance": "مالی", "customer": "مشتری", "supplier": "تأمین‌کننده",
        "product": "کالا",
    }
    for concept, candidates in concept_evidence.get("concepts", {}).items():
        for candidate in candidates[:5]:
            identity = identity_map.get(str(candidate.get("table_id") or ""))
            if identity:
                lines.append(
                    f"- فرضیه مفهومی «{concept_labels.get(concept, concept)}»: "
                    f"[{identity['schema']}].[{identity['table']}] "
                    f"(اطمینان {candidate.get('confidence', 'پایین')}؛ نیازمند اعتبارسنجی)"
                )
    validation = analysis.get("business_concept_validation") or {}
    for item in validation.get("results", [])[:20]:
        if item.get("status") == "live_sql_verified":
            lines.append(
                f"- بررسی فقط‌خواندنی [{item.get('schema')}].[{item.get('table')}] "
                f"برای مفهوم «{concept_labels.get(item.get('concept'), item.get('concept'))}»: "
                f"{item.get('row_count', 0):,} ردیف؛ این نتیجه فقط وجود داده و پوشش ستون‌ها را "
                "تأیید می‌کند و معنای تجاری همچنان تأییدنشده است."
            )
        elif item.get("status") in {"empty_table", "query_failed", "rejected"}:
            lines.append(
                f"- اعتبارسنجی زنده مفهوم «{concept_labels.get(item.get('concept'), item.get('concept'))}» "
                f"برای شناسه {item.get('table_id')}: {item.get('status')}؛ فرضیه تأیید نشد."
            )
    for candidate in lifecycle.get("candidates", [])[:10]:
        status_columns = "، ".join(candidate.get("status_columns", []))
        date_columns = "، ".join(candidate.get("date_columns", []))
        lines.append(
            f"- نامزد چرخه عمر سند: [{candidate.get('schema')}].[{candidate.get('table')}] "
            f"(ستون وضعیت: {status_columns or 'نامشخص'}؛ "
            f"ستون تاریخ: {date_columns or 'نامشخص'}؛ فرضیه تأییدنشده)"
        )
    glossary = analysis.get("business_glossary") or {}
    for entry in glossary.get("entries", [])[:10]:
        terms = entry.get("terms") or {}
        fa_terms = "، ".join(terms.get("fa", [])[:5])
        en_terms = ", ".join(terms.get("en", [])[:5])
        object_names = [
            f"[{item.get('schema')}].[{item.get('table')}]"
            for item in entry.get("objects", [])[:5] if item.get("table")
        ]
        if fa_terms or en_terms:
            lines.append(
                f"- واژه‌نامه موقت «{concept_labels.get(entry.get('concept'), entry.get('concept'))}»: "
                f"{fa_terms} / {en_terms}"
                + (f"؛ اشیای مرتبط: {', '.join(object_names)}" if object_names else "")
                + " (فرضیه، تأییدنشده)"
            )
    for pair in concept_evidence.get("header_detail_candidates", [])[:10]:
        header = pair.get("header") or {}
        detail = pair.get("detail") or {}
        if header.get("table") and detail.get("table"):
            lines.append(
                f"- الگوی احتمالی سربرگ/ردیف: [{header.get('schema')}].[{header.get('table')}] "
                f"← [{detail.get('schema')}].[{detail.get('table')}] "
                "(بر اساس FK و نقش ستون‌ها؛ هنوز تأیید تجاری نشده)"
            )
    structural = analysis.get("structural_role_evidence") or {}
    structural_labels = {
        "history_or_audit": "تاریخچه/ممیزی/لاگ",
        "reference": "جدول مرجع",
        "junction": "جدول واسط",
        "detail": "جدول جزئیات",
    }
    for item in structural.get("hypotheses", [])[:20]:
        if item.get("table"):
            lines.append(
                f"- فرضیه ساختاری «{structural_labels.get(item.get('role'), item.get('role'))}»: "
                f"[{item.get('schema')}].[{item.get('table')}] "
                "(تأییدنشده؛ نیازمند بررسی داده و قواعد کاربردی)"
            )
    for item in tables[:10]:
        if not isinstance(item, dict):
            continue
        identity = identity_map.get(str(item.get("table_id") or ""))
        if identity:
            evidence = item.get("evidence") or {}
            live_count = evidence.get("row_count")
            validation = (
                "؛ فقط وجود ردیف با SQL خواندنی بررسی شد (معنای تجاری تأیید نشده)"
                if item.get("validation") == "live_row_count_checked" else ""
            )
            count_text = f"؛ تعداد ردیف واقعی: {live_count:,}" if isinstance(live_count, int) else ""
            signals = evidence.get("matched_signal_groups") or []
            signal_text = f"؛ نشانه‌های ساختاری: {', '.join(signals)}" if signals else ""
            lines.append(
                f"- [{identity['schema']}].[{identity['table']}] — "
                f"{item.get('reason', 'شواهد داده‌ای و ساختاری')} "
                f"(اطمینان: {item.get('confidence', 'نامشخص')})"
                f"{validation}{count_text}{signal_text}"
            )
    if len(lines) == 1:
        return "مدل شناسه جدول معتبر و مستندی در پاسخ ارائه نکرد."
    relationship_evidence = analysis.get("relationship_evidence") or {}
    for path in relationship_evidence.get("indirect_paths", [])[:20]:
        names = []
        for table_id in path.get("table_ids", []):
            identity = identity_map.get(str(table_id))
            if identity:
                names.append(f"[{identity['schema']}].[{identity['table']}]")
        if len(names) >= 3:
            lines.append(
                "- مسیر غیرمستقیم مبتنی بر Foreign Key: "
                + " ← ".join(names)
                + f" ({path.get('hop_count')} مرحله؛ مدرک: FK)"
            )
    sampled = analysis.get("sampled_value_relationship_evidence") or {}
    for link in sampled.get("relationships", [])[:20]:
        left = link.get("from_table") or {}
        right = link.get("to_table") or {}
        relationship_label = (
            "- رابطه اعتبارسنجی‌شده مبتنی بر داده نمونه‌برداری‌شده: "
            if link.get("verified") else
            "- رابطه احتمالی مبتنی بر هم‌پوشانی داده نمونه‌برداری‌شده (بدون اتکا به نام ستون): "
        )
        lines.append(
            relationship_label
            + f"[{left.get('schema')}].[{left.get('table')}].[{left.get('column')}] "
            "↔ "
            f"[{right.get('schema')}].[{right.get('table')}].[{right.get('column')}] "
            f"(اشتراک {link.get('shared_distinct_value_count', 0)} مقدار متمایز؛ "
            f"پوشش نمونه {link.get('larger_sample_coverage', 0):.0%}؛ "
            + ("join فقط‌خواندنی اعتبارسنجی شد" if link.get("verified")
               else "تأییدنشده و نیازمند join خواندنی")
            + ")"
        )
    if sampled.get("truncated"):
        lines.append("محدودیت: فهرست روابط مبتنی بر نمونه داده به سقف تحلیل رسیده است.")
    probable = analysis.get("unconstrained_relationship_evidence") or {}
    for link in probable.get("relationships", [])[:20]:
        left = link.get("from_table") or {}
        right = link.get("to_table") or {}
        lines.append(
            "- رابطه احتمالی و تأییدنشده (بدون FK): "
            f"[{left.get('schema')}].[{left.get('table')}].[{left.get('column')}] "
            "↔ "
            f"[{right.get('schema')}].[{right.get('table')}].[{right.get('column')}] "
            f"(نوع داده سازگار؛ اطمینان پایین)"
        )
    if probable.get("truncated"):
        lines.append("محدودیت: فهرست روابط احتمالی به سقف تحلیل رسیده است.")
    if relationship_evidence.get("truncated"):
        lines.append("محدودیت: تعداد مسیرهای رابطه به سقف نمایش/تحلیل رسیده است.")
    if analysis.get("uncertainty"):
        lines.append("محدودیت: " + str(analysis["uncertainty"]))
    if profile.get("truncated") or profile.get("failed_table_count"):
        lines.append(f"پوشش: {profile.get('profiled_table_count', 0)} از {profile.get('total_table_count', 0)} جدول؛ خطای نمونه‌برداری: {profile.get('failed_table_count', 0)}")
    return "\n".join(lines)
