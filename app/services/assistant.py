import json
from decimal import Decimal
from numbers import Number

from app.knowledge import SchemaRetriever
from app.analysis.answer_provenance import build_answer_provenance
from app.analysis.claim_validation import safe_result_summary, validate_numeric_claims
from app.analysis.data_profiler import DataProfiler
from app.ollama import OllamaClient, OllamaError
from app.sqlserver.query import execute_select
from app.security import ReadOnlySqlError, validate_read_only_query


class AssistantError(RuntimeError):
    pass


class DatabaseAssistant:
    def __init__(self, ollama: OllamaClient, model: str, max_rows=500, timeout=30, knowledge_store=None, snapshot_id=None):
        if not model.strip():
            raise ValueError("An installed Ollama model must be selected")
        self.ollama, self.model = ollama, model
        self.max_rows, self.timeout = max_rows, timeout
        self.knowledge_store, self.snapshot_id = knowledge_store, snapshot_id

    def answer(self, connection, question, schema_snapshot):
        if not question.strip() or len(question) > 4000:
            raise ValueError("Question must contain 1 to 4000 characters")
        metadata_answer = self._answer_metadata_count(question, schema_snapshot)
        if metadata_answer is not None:
            return metadata_answer
        if self._asks_table_discovery(question):
            return self._discover_table_role(connection, question, schema_snapshot)
        retrieved = SchemaRetriever().retrieve(schema_snapshot, question)
        schema_context = SchemaRetriever.to_prompt_json(retrieved)
        profile = (self.knowledge_store.get_cached_analysis(
            self.snapshot_id, "table_profile", DataProfiler.VERSION
        ) if self.knowledge_store and self.snapshot_id is not None else None)
        if profile:
            try:
                context_payload = json.loads(schema_context)
                context_payload["database_wide_data_profile"] = self._rank_profile_tables(
                    profile, question, limit=40
                )
                schema_context = json.dumps(context_payload, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                pass
        messages = [
            {"role": "system", "content": (
                "You are an expert SQL Server database analyst and reporting assistant. "
                "Return ONLY JSON with keys sql, explanation, and chart. sql must be exactly "
                "one read-only T-SQL SELECT query. Never use DML, DDL, EXEC, stored procedures, "
                "SELECT INTO, dynamic SQL, OPENROWSET, OPENQUERY, linked servers, sequence "
                "advancement, or side effects. Use only objects and columns present in the "
                "supplied catalog and database_wide_data_profile. The profile contains " 
                "column names, SQL types and aggregate sample shapes, not raw cell values. " 
                "Use it to identify likely business tables and measure columns, then verify " 
                "with joins and filters grounded in catalog relationships. If the catalog " 
                "does not support the question, return "
                "{\"sql\":null,\"explanation\":\"Insufficient schema information\","
                "\"chart\":null}. Do not invent table or column names. Never request "
                "credentials or expose secrets. Support questions about database structure, "
                "schemas, tables, views, columns, data types, keys, constraints, indexes, "
                "relationships, procedures, functions, triggers, permissions, and actual "
                "stored data. For data questions write useful aggregate/report SELECT queries "
                "when appropriate. For chart/report requests, chart may be an object with "
                "type (bar, line, pie, doughnut, area, or scatter), title, x_key, and y_key using exact result column "
                "names; otherwise chart must be null. Choose a chart only when result columns "
                "support it. Do not return Markdown or prose outside JSON."
            )},
            {"role": "user", "content": f"Database catalog JSON:\n{schema_context}\n\nQuestion:\n{question}"}
        ]
        try:
            raw = self.ollama.chat(self.model, messages, response_format="json")
            payload = self._parse(raw)
            sql = payload.get("sql")
            if not isinstance(sql, str) or not sql.strip():
                return {"answer": str(payload.get("explanation") or
                    "برای پاسخ به این سؤال اطلاعات ساختاری کافی وجود ندارد."),
                    "sql": None, "data": None, "chart": None}
            try:
                sql = validate_read_only_query(sql)
            except ReadOnlySqlError as exc:
                raise AssistantError(str(exc)) from exc
            from app.analysis.query_reference_validator import (
                UnknownDatabaseReference, validate_query_references,
            )
            try:
                sql = validate_query_references(sql, schema_snapshot)
            except UnknownDatabaseReference as exc:
                return {
                    "answer": (
                        "نام جدول یا ستون تولیدشده با کاتالوگ اسکن‌شده تطبیق ندارد؛ "
                        "برای جلوگیری از پاسخ حدسی، هیچ کوئری اجرا نشد."
                    ),
                    "sql": None,
                    "data": {"validation": "catalog_reference_rejected",
                             "reason": str(exc)},
                    "chart": None,
                }
            result = execute_select(connection, sql, self.max_rows, self.timeout)
            summary = self.ollama.chat(self.model, [
                {"role": "system", "content": (
                    "Write a clear database report answering the user's question using only "
                    "the supplied query result. Include meaningful totals, comparisons, units, "
                    "and caveats when supported. If no rows are returned, say so. Do not infer "
                    "facts absent from the result. Respond in the language of the question."
                )},
                {"role": "user", "content": (
                    f"Question: {question}\nResult JSON: "
                    f"{json.dumps(result, ensure_ascii=False, default=str)[:50000]}"
                )}
            ])
            claim_validation = validate_numeric_claims(summary, result)
            if not claim_validation["valid"]:
                summary = safe_result_summary(result)
            chart = self._validated_chart(payload.get("chart"), result)
            provenance = build_answer_provenance(
                result["sql"], schema_snapshot, self.snapshot_id, result
            )
            return {"answer": summary, "sql": result["sql"],
                    "data": {k: v for k, v in result.items() if k != "sql"},
                    "provenance": provenance, "claim_validation": claim_validation,
                    "chart": chart}
        except (OllamaError, ValueError) as exc:
            raise AssistantError(str(exc)) from exc

    @staticmethod
    def _rank_profile_tables(profile, question, limit=40):
        import re

        normalized = question.replace("ي", "ی").replace("ك", "ک").casefold()
        tokens = set(re.findall(r"[\w]+", normalized))
        synonym_groups = (
            {"فروش", "فروخته", "فاکتور", "فاکتوری", "sales", "sale", "invoice", "order"},
            {"موجودی", "مانده", "انبار", "stock", "inventory", "onhand", "balance", "quantity", "qty"},
            {"پیچ", "مهره", "واشر", "bolt", "screw", "nut", "washer"},
            {"خرید", "خریداری", "purchase", "buy", "procurement"},
        )
        expanded = set(tokens)
        for group in synonym_groups:
            if tokens & group:
                expanded.update(group)
        ranked = []
        for table in profile.get("tables", []):
            table_tokens = set(table.get("semantic_tokens", []))
            column_tokens = set()
            for column in table.get("columns", []):
                column_tokens.update(column.get("semantic_tokens", []))
            score = len(expanded & table_tokens) * 12 + len(expanded & column_tokens) * 4
            if score:
                ranked.append((score, table))
        ranked.sort(key=lambda item: (
            item[0], item[1].get("relationship_count", 0),
            item[1].get("approximate_row_count") or 0
        ), reverse=True)
        return [
            {**table, "columns": table.get("columns", [])[:40]}
            for _, table in ranked[:limit]
        ]

    @staticmethod
    def _asks_table_discovery(question):
        normalized = question.replace("ي", "ی").replace("ك", "ک").casefold()
        asks_table = any(term in normalized for term in (
            "جدول", "تیبل", "table", "مخزن", "محل نگهداری", "آبجکت", "object"
        ))
        discovery_intent = any(term in normalized for term in (
            "اسم", "نام", "کدام", "کدوم", "چیست", "چیه", "پیدا", "تشخیص",
            "شناسایی", "معرفی", "مشخص", "تعیین", "مرتبط", "وابسته",
            "رابطه", "روابط", "ارتباط", "ساختار", "کجاست", "which",
            "identify", "find", "related", "relationship", "structure",
            "describe", "explain"
        ))
        # A domain-qualified table/column request is discovery even when the
        # user phrases it as an imperative (for example: "tables related to sales").
        domain_terms = (
            "فروش", "فاکتور", "سفارش", "خرید", "انبار", "موجودی",
            "sales", "invoice", "order", "purchase", "inventory", "stock"
        )
        return asks_table and (discovery_intent or any(term in normalized for term in domain_terms))

    def _discover_table_role(self, connection, question, snapshot):
        cache_key = "semantic_discovery_v2:" + question.strip().casefold()
        profile = (self.knowledge_store.get_cached_analysis(self.snapshot_id, "table_profile", DataProfiler.VERSION)
                   if self.knowledge_store and self.snapshot_id is not None else None)
        if profile is None:
            profile = DataProfiler().profile(connection, snapshot)
            if self.knowledge_store and self.snapshot_id is not None:
                self.knowledge_store.save_cached_analysis(self.snapshot_id, "table_profile", DataProfiler.VERSION, profile)
        cached_analysis = (self.knowledge_store.get_cached_analysis(self.snapshot_id, "semantic_discovery", cache_key)
                           if self.knowledge_store and self.snapshot_id is not None else None)
        if cached_analysis is not None:
            from app.analysis.table_validator import validate_discovery_candidates
            cached_analysis = validate_discovery_candidates(
                connection, cached_analysis, profile, snapshot, self.timeout
            )
            cached_analysis = self._attach_relationship_evidence(cached_analysis, profile, snapshot, connection, self.timeout)
            return {"answer": self._format_discovery_answer(cached_analysis, profile), "sql": None,
                    "data": {"analysis": cached_analysis, "profile_summary": {
                        "profiled_table_count": profile["profiled_table_count"],
                        "total_table_count": profile["total_table_count"],
                        "failed_table_count": profile["failed_table_count"],
                        "truncated": profile["truncated"], "raw_values_disclosed": False},
                        "cache": "hit", "live_validation": True}, "chart": None}
        all_tables = profile.get("tables", [])
        if not all_tables:
            return {"answer": "هیچ جدولی در نمایه دانش ثبت نشده است.", "sql": None, "data": {"profile": profile}, "chart": None}

        # Search every indexed table and every indexed column before selecting prompt evidence.
        normalized = question.replace("ي", "ی").replace("ك", "ک").casefold()
        tokens = set(__import__("re").findall(r"[\w]+", normalized))
        synonym_groups = (
            {"فروش", "فروخته", "فاکتور", "فاکتوری", "sales", "sale", "invoice", "order"},
            {"موجودی", "مانده", "stock", "inventory", "onhand", "balance", "quantity"},
            {"پیچ", "مهره", "واشر", "bolt", "screw", "nut", "washer"},
            {"خرید", "خریداری", "purchase", "buy", "procurement"},
        )
        expanded = set(tokens)
        for group in synonym_groups:
            if tokens & group:
                expanded.update(group)
        ranked_tables = []
        for table in all_tables:
            table_tokens = set(table.get("semantic_tokens", []))
            column_tokens = set()
            for column in table.get("columns", []):
                column_tokens.update(column.get("semantic_tokens", []))
            score = len(expanded & table_tokens) * 12 + len(expanded & column_tokens) * 4
            if score:
                ranked_tables.append((score, table))
        ranked_tables.sort(key=lambda item: (item[0], item[1].get("relationship_count", 0),
                                               item[1].get("approximate_row_count") or 0),
                           reverse=True)
        if not ranked_tables:
            ranked_tables = sorted(((0, table) for table in all_tables),
                key=lambda item: (item[1].get("relationship_count", 0),
                                  item[1].get("approximate_row_count") or 0), reverse=True)
        selected_tables = [item[1] for item in ranked_tables[:40]]
        id_by_identity = {(value["schema"].casefold(), value["table"].casefold()): key
                          for key, value in profile["table_identity_map"].items()}
        candidate_ids = {item["table_id"] for item in selected_tables}
        from app.analysis.relationship_graph import build_relationship_evidence
        relationship_evidence = build_relationship_evidence(
            snapshot, id_by_identity, candidate_ids, max_hops=4, max_paths=200
        )
        relationship_graph = relationship_evidence["direct_relationships"]
        compact_candidates = []
        for candidate in selected_tables:
            compact_candidates.append({**candidate, "columns": candidate.get("columns", [])[:40]})
        prompt = {
            "question": question,
            "analysis_method": profile["method"],
            "search_scope": "all indexed tables and columns; no global top-N prefilter",
            "matched_table_count": len(ranked_tables),
            "profiled_table_count": profile["profiled_table_count"],
            "total_table_count": profile["total_table_count"],
            "candidates": compact_candidates,
            "relationship_graph": relationship_graph,
            "indirect_relationship_paths": relationship_evidence["indirect_paths"],
            "unconstrained_relationships": __import__(
                "app.analysis.unconstrained_relationships",
                fromlist=["discover_unconstrained_relationships"],
            ).discover_unconstrained_relationships(profile, candidate_ids, max_pairs=200),
            "business_concept_hypotheses": __import__(
                "app.analysis.business_concepts",
                fromlist=["discover_business_concepts"],
            ).discover_business_concepts(profile, snapshot, candidate_ids),
            "structural_role_hypotheses": __import__(
                "app.analysis.structural_roles",
                fromlist=["discover_structural_roles"],
            ).discover_structural_roles(profile, snapshot, candidate_ids)["hypotheses"],
            "relationship_path_limits": {
                "max_hops": relationship_evidence["max_hops"],
                "truncated": relationship_evidence["truncated"],
            },
            "instructions": (
                "Identify the requested business-data table(s). Table, schema and column "
                "names are meaningful semantic evidence and must be considered together "
                "with data types, sampled value kinds, row counts, cardinality and FK links. "
                "Do not rely on names alone: confirm with structural and data-shape evidence. "
                "Return JSON: role, tables [{table_id,reason,confidence}], evidence, uncertainty. "
                "Confidence low/medium/high. If evidence is insufficient return role unknown. "
                "Non-FK column-name/type matches are only probable hints, never proven joins; "
                "do not present them as verified relationships. Structural-role hypotheses "
                "are unvalidated and must not be presented as confirmed business meaning."
            ),
        }
        try:
            prompt_json = self._fit_discovery_prompt(prompt, max_chars=90000)
            raw = self.ollama.chat(self.model, [
                {"role": "system", "content": (
                    "You are a database forensic analyst. Analyze semantic object names, "
                    "column names, SQL types, value-shape evidence and relationships. "
                    "Names are evidence, not proof. Return JSON only."
                )},
                {"role": "user", "content": prompt_json},
            ], response_format="json")
            analysis = self._parse_discovery(raw)
            from app.analysis.table_validator import validate_discovery_candidates
            analysis = validate_discovery_candidates(
                connection, analysis, profile, snapshot, self.timeout
            )
            analysis = self._attach_relationship_evidence(analysis, profile, snapshot, connection, self.timeout)
            if self.knowledge_store and self.snapshot_id is not None:
                self.knowledge_store.save_cached_analysis(
                    self.snapshot_id, "semantic_discovery", cache_key, analysis)
        except (OllamaError, ValueError) as exc:
            raise AssistantError(str(exc)) from exc
        return {"answer": self._format_discovery_answer(analysis, profile), "sql": None, "data": {"analysis": analysis, "profile_summary": {"profiled_table_count": profile["profiled_table_count"], "total_table_count": profile["total_table_count"], "failed_table_count": profile["failed_table_count"], "truncated": profile["truncated"], "raw_values_disclosed": False, "cache": "miss"}, "live_validation": True}, "chart": None}

    @staticmethod
    def _attach_relationship_evidence(analysis, profile, snapshot, connection=None, timeout=30):
        from app.analysis.relationship_graph import build_relationship_evidence

        identity_map = {
            (str(value.get("schema") or "").casefold(),
             str(value.get("table") or "").casefold()): table_id
            for table_id, value in profile.get("table_identity_map", {}).items()
        }
        candidate_ids = {
            str(item.get("table_id"))
            for item in analysis.get("tables", [])
            if isinstance(item, dict) and item.get("table_id")
        }
        analysis["relationship_evidence"] = build_relationship_evidence(
            snapshot, identity_map, candidate_ids, max_hops=4, max_paths=200
        )
        from app.analysis.unconstrained_relationships import (
            discover_unconstrained_relationships,
        )
        analysis["unconstrained_relationship_evidence"] = (
            discover_unconstrained_relationships(profile, candidate_ids, max_pairs=200)
        )
        from app.analysis.business_concepts import discover_business_concepts
        analysis["business_concept_evidence"] = discover_business_concepts(profile, snapshot)
        if connection is not None:
            from app.analysis.business_concept_validator import (
                validate_business_concept_candidates,
            )
            analysis["business_concept_validation"] = (
                validate_business_concept_candidates(
                    connection,
                    analysis["business_concept_evidence"],
                    profile,
                    snapshot,
                    timeout=timeout,
                )
            )
        from app.analysis.business_glossary import build_business_glossary
        analysis["business_glossary"] = build_business_glossary(
            analysis["business_concept_evidence"]
        )
        from app.analysis.structural_roles import discover_structural_roles
        analysis["structural_role_evidence"] = discover_structural_roles(
            profile, snapshot, candidate_ids
        )
        return analysis

    @staticmethod
    def _fit_discovery_prompt(prompt, max_chars=90000):
        # Compact every evidence family deterministically while preserving table
        # identity and valid JSON. Relationship hints were previously omitted
        # from the reduction loop and could alone exceed the entire budget.
        compact = json.loads(json.dumps(prompt, ensure_ascii=False, default=str))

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

            # First reduce column payloads but retain their names and SQL types.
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
                ("business_concept_hypotheses", 0),
                ("structural_role_hypotheses", 0),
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
                         ("column", "column_name", "data_type", "is_nullable",
                          "semantic_tokens", "semantic_roles", "sample_value_kinds")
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
            compact.pop("business_concept_hypotheses", None)
            compact.pop("structural_role_hypotheses", None)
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
                validation = "؛ شمارش زنده SQL تأیید شد" if item.get("validation") == "live_sql_verified" else ""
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
    @staticmethod
    def _answer_metadata_count(question, snapshot):
        normalized = question.replace("ي", "ی").replace("ك", "ک").casefold()
        asks_count = any(term in normalized for term in ("تعداد", "چند", "count", "how many"))
        asks_tables = any(term in normalized for term in ("جدول", "تیبل", "table"))
        if not (asks_count and asks_tables):
            return None

        catalog = snapshot.get("catalog", {})
        table_count = len(catalog.get("table_details", []))
        return {
            "answer": f"تعداد جدول‌های کاربری دیتابیس برابر با {table_count:,} عدد است.",
            "sql": None,
            "data": {"table_count": table_count, "source": "saved_database_catalog"},
            "chart": None,
        }

    @staticmethod
    def _validated_chart(chart, result):
        if not isinstance(chart, dict):
            return None
        chart_type = chart.get("type")
        x_key, y_key = chart.get("x_key"), chart.get("y_key")
        columns = result.get("columns", [])
        if chart_type not in {"bar", "line", "pie", "doughnut", "area", "scatter"} or x_key not in columns or y_key not in columns:
            return None
        rows = result.get("rows", [])
        numeric = [row.get(y_key) for row in rows]
        if not numeric or not all(isinstance(value, (Number, Decimal)) and not isinstance(value, bool)
                                  for value in numeric):
            return None
        return {"type": chart_type, "title": str(chart.get("title") or "گزارش نموداری")[:160],
                "x_key": x_key, "y_key": y_key}

    @staticmethod
    def _parse(raw):
        text = raw.strip()
        import re
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        start = text.find("{")
        if start < 0:
            raise AssistantError("Model did not return a JSON object")
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise AssistantError("Model did not return valid JSON") from exc
        if not isinstance(value, dict) or set(value) - {"sql", "explanation", "chart"}:
            raise AssistantError("Model response has an invalid structure")
        return value
