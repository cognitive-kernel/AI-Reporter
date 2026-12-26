"""End-to-end evidence-gated answer pipeline composed from independent engines."""
# ruff: noqa: F401
import json
import pyodbc

from app.analysis.answer_provenance import build_answer_provenance
from app.analysis.data_profiler import DataProfiler
from app.knowledge import SchemaRetriever
from app.analysis.opaque_catalog import OpaqueCatalog, OpaqueCatalogError
from app.llm import LLMProviderError
from app.security import ReadOnlySqlError
from app.services.errors import AssistantError
from app.services.date_context import resolve_persian_dates, resolve_persian_month_ranges
from app.observability import observe_retrieval, observe_sql_repair


class AnswerPipeline:
    def answer(self, connection, question, schema_snapshot):
        if not question.strip() or len(question) > 4000:
            raise ValueError("Question must contain 1 to 4000 characters")
        opaque_catalog = OpaqueCatalog(schema_snapshot)
        resolved_date_context = {
            "explicit_dates": resolve_persian_dates(question),
            "named_month_ranges": resolve_persian_month_ranges(question),
        }
        effective_date_range = None
        month_ranges = resolved_date_context["named_month_ranges"]
        if len(month_ranges) == 1:
            effective_date_range = (
                month_ranges[0]["gregorian_start"],
                month_ranges[0]["gregorian_end_exclusive"],
            )
        retrieved = SchemaRetriever().retrieve(schema_snapshot, question)
        schema_context = SchemaRetriever.to_prompt_json(retrieved)
        profile = (self.knowledge_store.get_cached_analysis(
            self.snapshot_id, "table_profile", DataProfiler.VERSION
        ) if self.knowledge_store and self.snapshot_id is not None else None)
        profile_candidates = []
        lifecycle_hypotheses_context = []
        live_status_context = None
        if profile:
            try:
                profile_candidates = self._rank_profile_tables(profile, question, limit=12)
                profile_candidates = self._augment_profile_candidates_with_embeddings(
                    profile, question, profile_candidates, limit=30
                )
            except (TypeError, ValueError):
                profile_candidates = []

        try:
            question_plan = self._plan_question(
                question, schema_context, schema_snapshot, profile,
                profile_candidates, opaque_catalog,
            )
        except Exception as exc:
            dictionary_entry = self._save_unresolved_dictionary(
                question,
                {
                    "intent": "unresolved database question",
                    "operation": "question_planning",
                    "ambiguities": ["The model could not produce a valid database action plan."],
                },
            )
            return {
                "answer": (
                    "تحلیل معنایی سؤال برای انتخاب مسیر امن پاسخ‌گویی کامل نشد. "
                    "لطفاً سؤال را دقیق‌تر بیان کنید یا اسکن دیتابیس را بررسی کنید."
                ),
                "sql": None,
                "data": {
                    "validation": "question_planning_failed",
                    "error_type": type(exc).__name__,
                    "execution_blocked": True,
                },
                "semantic_dictionary": dictionary_entry,
                "chart": None,
            }

        if question_plan["action"] == "clarify" or question_plan["confidence"] < 0.4:
            clarifying_question = (
                question_plan.get("clarifying_question")
                or "لطفاً مشخص کنید دقیقاً کدام اطلاعات یا محاسبه را از دیتابیس می‌خواهید."
            )
            dictionary_entry = self._save_unresolved_dictionary(
                question,
                {
                    "intent": "ambiguous database question",
                    "operation": question_plan.get("semantic_operation", "unknown"),
                    "ambiguities": [clarifying_question],
                },
            )
            return {
                "answer": clarifying_question,
                "sql": None,
                "data": {"question_plan": question_plan, "execution_blocked": True},
                "semantic_dictionary": dictionary_entry,
                "chart": None,
            }

        if question_plan["action"] == "catalog_query":
            from app.services.catalog_query import execute_catalog_query
            catalog_result = execute_catalog_query(
                question_plan["catalog_request"],
                schema_snapshot,
                profile=profile,
                opaque_catalog=opaque_catalog,
            )
            catalog_answer = catalog_result["answer"]
            catalog_claim_validation = None
            if (
                catalog_result["status"] == "completed"
                and question_plan["catalog_request"]["operation"] != "count"
                and (catalog_result.get("data") or {}).get("rows")
            ):
                try:
                    catalog_context = dict(catalog_result["data"])
                    catalog_rows = list(catalog_context.get("rows") or [])
                    catalog_context["rows"] = catalog_rows[:30]
                    catalog_context["prompt_rows_included"] = len(catalog_context["rows"])
                    catalog_context["prompt_rows_truncated"] = len(catalog_rows) > 30
                    candidate_answer = self.answer_composer.compose_catalog(
                        self._chat_name_blind,
                        opaque_catalog,
                        question,
                        self.model,
                        catalog_context,
                    )
                    catalog_claim_validation = self.claim_validator.validate(
                        candidate_answer, catalog_context
                    )
                    if catalog_claim_validation["valid"]:
                        catalog_answer = candidate_answer
                except Exception:
                    catalog_claim_validation = {
                        "valid": False,
                        "reason": "catalog_explanation_unavailable",
                    }
            return {
                "answer": catalog_answer,
                "sql": None,
                "data": {
                    "catalog_query": catalog_result["data"],
                    "status": catalog_result["status"],
                    "question_plan": question_plan,
                    "claim_validation": catalog_claim_validation,
                    "catalog_provenance": {
                        "snapshot_id": self.snapshot_id,
                        "collection": catalog_result.get("collection"),
                        "operation": catalog_result.get("operation"),
                        "source": "saved_database_catalog",
                    },
                },
                "semantic_dictionary": None,
                "chart": None,
            }

        if question_plan["action"] in {"semantic_discovery", "stored_value_search"}:
            discovery_result = self._discover_table_role(
                connection, question, schema_snapshot, question_plan=question_plan,
            )
            discovery_result.setdefault("data", {})["question_plan"] = question_plan
            return discovery_result

        if question_plan["action"] not in {"data_report", "document_lifecycle"}:
            raise AssistantError("Model selected an unsupported database action")
        if (
            profile is None
            and self.knowledge_store
            and self.snapshot_id is not None
            and question_plan["semantic_operation"] != "scalar"
        ):
            return {
                "answer": (
                    "برای تهیه گزارش از داده‌های واقعی، ابتدا اسکن دستی دیتابیس را اجرا کنید "
                    "تا ساختار و پروفایل داده‌ها در ایندکس محلی ثبت شود."
                ),
                "sql": None,
                "semantic_dictionary": self._save_unresolved_dictionary(
                    question,
                    {
                        "intent": "database profile required",
                        "operation": question_plan["semantic_operation"],
                        "ambiguities": ["The local table profile is missing; a manual scan is required."],
                    },
                ),
                "data": {"validation": "profile_missing", "scan_required": True},
                "chart": None,
            }

        approved_business_rules_context = (
            self._compiled_approved_business_rule_context(
                schema_snapshot, effective_date_range=effective_date_range
            )
        )
        if profile:
            try:
                context_payload = json.loads(schema_context)
                context_payload["user_confirmed_business_formulas"] = (
                    self._approved_business_formula_context(schema_snapshot)
                )
                context_payload["user_approved_business_rules"] = (
                    approved_business_rules_context
                )
                from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION, build_semantic_map
                semantic_map_version = f"{SEMANTIC_MAP_VERSION}:{profile.get('method')}"
                semantic_map = (
                    self.knowledge_store.get_cached_analysis(
                        self.snapshot_id, "semantic_map", semantic_map_version
                    )
                    if self.knowledge_store and self.snapshot_id is not None else None
                )
                if semantic_map is None:
                    semantic_map = build_semantic_map(
                        profile, schema_snapshot, defer_inference=True,
                    )
                    if self.knowledge_store and self.snapshot_id is not None:
                        self.knowledge_store.save_cached_analysis(
                            self.snapshot_id, "semantic_map", semantic_map_version, semantic_map
                        )
                semantic_sources = (
                    (semantic_map.get("business_concept_evidence") or {}).get("hypotheses", [])
                    + (semantic_map.get("structural_role_evidence") or {}).get("hypotheses", [])
                    + (semantic_map.get("data_shape_evidence") or {}).get("hypotheses", [])
                )
                if question_plan["include_document_lifecycle"]:
                    semantic_sources += (
                        semantic_map.get("document_lifecycle_evidence") or {}
                    ).get("candidates", [])
                semantic_sources = sorted(
                    (item for item in semantic_sources if isinstance(item, dict)),
                    key=lambda item: (
                        float(item.get("confidence_score") or 0),
                        float(item.get("score") or 0),
                    ),
                    reverse=True,
                )
                candidate_ids = {
                    str(item.get("table_id")) for item in profile_candidates
                    if item.get("table_id")
                }
                profile_by_id = {
                    str(item.get("table_id")): item
                    for item in profile.get("tables", [])
                    if item.get("table_id")
                }
                # Add a small number of independently derived semantic-map
                # candidates so the fixed structural top-N is not a hard boundary.
                for hypothesis in semantic_sources:
                    table_id = str(hypothesis.get("table_id") or "")
                    if not table_id or table_id in candidate_ids or table_id not in profile_by_id:
                        continue
                    restored = profile_by_id[table_id]
                    profile_candidates.append({
                        **restored,
                        "retrieval_method": "versioned_semantic_map_evidence",
                        "retrieval_evidence": {
                            "source": "semantic_map",
                            "role": (
                                hypothesis.get("role")
                                or hypothesis.get("concept")
                                or hypothesis.get("candidate_role")
                            ),
                            "confidence": hypothesis.get("confidence"),
                            "confidence_score": hypothesis.get("confidence_score"),
                            "evidence": hypothesis.get("evidence", []),
                        },
                        "columns": restored.get("columns", [])[:12],
                    })
                    candidate_ids.add(table_id)
                    if len(candidate_ids) >= 20:
                        break
                if self.knowledge_store and self.snapshot_id is not None:
                    from app.analysis.question_dictionary import relevant_dictionary_entries
                    dictionary_index = self.knowledge_store.get_cached_analysis(
                        self.snapshot_id, "question_dictionary", "recent"
                    ) or []
                    candidate_tables = {
                        f"{item.get('schema')}.{item.get('table')}".casefold()
                        for item in profile_candidates
                    }
                    dictionary_entries = relevant_dictionary_entries(
                        dictionary_index, candidate_tables, limit=12
                    )
                    # Rehydrate a few previously validated table references from
                    # this exact snapshot so similar questions can reuse mappings
                    # even when structural ranking alone would omit the table.
                    by_identity = {
                        f"{item.get('schema')}.{item.get('table')}".casefold(): item
                        for item in profile.get("tables", [])
                    }
                    for entry in dictionary_entries:
                        for table_ref in entry.get("tables", []):
                            identity = str(table_ref).casefold()
                            if identity in candidate_tables or identity not in by_identity:
                                continue
                            restored = by_identity[identity]
                            profile_candidates.append({
                                **restored,
                                "retrieval_method": "validated_semantic_question_dictionary",
                                "retrieval_evidence": {
                                    "source": "prior_question_dictionary",
                                    "intent": entry.get("intent", ""),
                                },
                                "columns": restored.get("columns", [])[:25],
                            })
                            candidate_tables.add(identity)
                            if len(candidate_tables) >= 24:
                                break
                        if len(candidate_tables) >= 24:
                            break
                    context_payload["prior_semantic_question_dictionary"] = dictionary_entries
                context_payload["database_wide_data_profile"] = (
                    self._model_safe_profile_candidates(
                        profile_candidates,
                        allow_value_terms=self._ollama_endpoint_is_loopback(self.ollama),
                    )
                )
                context_payload["relationship_coverage"] = (
                    (profile.get("data_relationships") or {}).get("relationship_coverage")
                    or {"complete": True, "status": "not_reported"}
                )
                context_payload["static_sql_module_evidence"] = self._relevant_static_module_evidence(
                    profile_candidates, schema_snapshot
                )
                candidate_ids = {item.get("table_id") for item in profile_candidates}
                business_evidence = semantic_map.get("business_concept_evidence") or {}
                structural_evidence = semantic_map.get("structural_role_evidence") or {}
                shape_evidence = semantic_map.get("data_shape_evidence") or {}
                lifecycle_evidence = semantic_map.get("document_lifecycle_evidence") or {}
                context_payload["semantic_map_summary"] = {
                    "version": semantic_map_version,
                    "table_count": semantic_map.get("table_count", 0),
                    "business_concept_hypothesis_count": business_evidence.get("hypothesis_count", 0),
                    "structural_hypothesis_count": structural_evidence.get("hypothesis_count", 0),
                    "data_shape_hypothesis_count": shape_evidence.get("hypothesis_count", 0),
                    "document_lifecycle_candidate_count": lifecycle_evidence.get("candidate_count", 0),
                    "document_lifecycle_candidates_truncated": lifecycle_evidence.get("truncated", False),
                    "relationship_count": semantic_map.get("data_relationship_count", 0),
                    "raw_values_disclosed": False,
                }
                lifecycle_hypotheses_context = [
                    item for item in lifecycle_evidence.get("candidates", [])
                    if item.get("table_id") in candidate_ids
                ][:20]
                context_payload["document_lifecycle_hypotheses"] = (
                    lifecycle_hypotheses_context
                )
                if question_plan["include_document_lifecycle"]:
                    if not self._ollama_endpoint_is_loopback(self.ollama):
                        live_status_context = {
                            "method": "live_grouped_document_status_scan_v1",
                            "status": "withheld_non_local_model",
                            "complete": False,
                            "reason": (
                                "Distinct status labels are withheld because the configured "
                                "Ollama endpoint is not a loopback address."
                            ),
                            "validated_transition_count": 0,
                            "persisted": False,
                        }
                    else:
                        try:
                            from app.analysis.document_lifecycle import (
                                collect_live_status_frequencies,
                            )
                            live_status_context = collect_live_status_frequencies(
                                    connection,
                                    profile,
                                    schema_snapshot,
                                    lifecycle_evidence,
                                    timeout=min(int(self.timeout), 5),
                                    max_elapsed_seconds=30,
                                    max_queries=12,
                                )
                        except Exception as exc:
                            live_status_context = {
                                "method": "live_grouped_document_status_scan_v1",
                                "status": "unavailable",
                                "complete": False,
                                "error_type": type(exc).__name__,
                                "validated_transition_count": 0,
                                "persisted": False,
                            }
                context_payload["business_concept_hypotheses"] = [
                    item for item in business_evidence.get("hypotheses", [])
                    if item.get("table_id") in candidate_ids
                ][:30]
                context_payload["structural_role_hypotheses"] = [
                    item for item in structural_evidence.get("hypotheses", [])
                    if item.get("table_id") in candidate_ids
                ][:30]
                context_payload["data_shape_hypotheses"] = [
                    item for item in shape_evidence.get("hypotheses", [])
                    if item.get("table_id") in candidate_ids
                ][:30]
                context_payload["header_detail_hypotheses"] = [
                    item for item in business_evidence.get("header_detail_candidates", [])
                    if item.get("header_table_id") in candidate_ids
                    or item.get("detail_table_id") in candidate_ids
                ][:20]
                context_payload["sampled_value_relationships"] = [
                    link for link in (profile.get("data_relationships") or {}).get(
                        "relationships", []
                    )
                    if link.get("from_table_id") in candidate_ids
                    or link.get("to_table_id") in candidate_ids
                ][:50]
                if self.knowledge_store and schema_snapshot.get("source"):
                    context_payload["user_confirmed_semantic_corrections"] = (
                        self._semantic_memory_context(schema_snapshot["source"])
                    )
                # Keep the bounded lifecycle evidence outside the catalog compactor:
                # current grouped status labels must not disappear when metadata is large.
                context_payload.pop("document_lifecycle_hypotheses", None)
                context_payload.pop("live_document_lifecycle_status_evidence", None)
                schema_context = SchemaRetriever.to_prompt_json(context_payload)
            except (TypeError, ValueError):
                pass
        business_rule_intent = {"rules": [], "relevant_rule_ids": []}
        if approved_business_rules_context:
            from app.analysis.business_rule_intent import (
                BusinessRuleIntentError, build_business_rule_intent_messages,
                parse_business_rule_intent,
            )
            try:
                intent_raw = self._chat_name_blind(opaque_catalog, question, 
                    self.model,
                    build_business_rule_intent_messages(
                        question, approved_business_rules_context
                    ),
                    response_format="json",
                    max_output_tokens=min(
                        1536, 128 + len(approved_business_rules_context) * 48
                    ),
                )
                business_rule_intent = parse_business_rule_intent(
                    intent_raw, approved_business_rules_context
                )
            except (BusinessRuleIntentError, LLMProviderError, ValueError) as exc:
                return {
                    "answer": (
                        "پیش از تولید SQL، ارتباط معنایی سؤال با قواعد تجاری تأییدشده "
                        "با اطمینان کافی مشخص نشد؛ برای جلوگیری از محاسبه بر مبنای "
                        "تعریف اشتباه، اجرای پرس‌وجو متوقف شد."
                    ),
                    "sql": None,
                    "data": {
                        "validation": "business_rule_intent_uncertain",
                        "execution_blocked": True,
                        "reason": str(exc)[:200],
                    },
                    "semantic_dictionary": self._save_unresolved_dictionary(
                        question,
                        {
                            "intent": "business rule relevance unresolved",
                            "operation": "business_rule_intent_extraction",
                            "ambiguities": ["Approved business-rule relevance was uncertain."],
                        },
                    ),
                    "chart": None,
                }
            rules_by_intent_id = {
                item["id"]: item for item in approved_business_rules_context
            }
            for relevant_id in business_rule_intent["relevant_rule_ids"]:
                relevant_rule = rules_by_intent_id[relevant_id]
                if relevant_rule.get("compiler_status") != "compiled_fragments_only":
                    return {
                        "answer": (
                            "قاعده تجاری مرتبط با سؤال تأیید شده است، اما تعریف آن "
                            "با اطلاعات و محدودیت‌های فعلی قابل کامپایل امن نیست؛ "
                            "اجرای SQL متوقف شد."
                        ),
                        "sql": None,
                        "data": {
                            "validation": "relevant_approved_business_rule_not_compilable",
                            "business_rule_id": relevant_id,
                            "compiler_reason": relevant_rule.get("compiler_reason"),
                            "execution_blocked": True,
                        },
                        "semantic_dictionary": self._save_unresolved_dictionary(
                            question,
                            {
                                "intent": "approved business rule requires unsupported semantics",
                                "operation": "business_rule_compilation",
                                "ambiguities": ["A relevant approved rule cannot be compiled safely."],
                            },
                        ),
                        "chart": None,
                    }

        messages = self.sql_planner.build_messages(
            schema_context=schema_context,
            lifecycle_hypotheses_context=lifecycle_hypotheses_context,
            live_status_context=live_status_context,
            resolved_date_context=resolved_date_context,
            question=question,
            question_plan=question_plan,
            business_rule_intent=business_rule_intent,
            approved_business_rules_context=approved_business_rules_context,
        )
        try:
            raw = self._chat_name_blind(opaque_catalog, question, self.model, messages, response_format="json", max_output_tokens=768)
            try:
                payload = self._restore_opaque_payload(self._parse(raw), opaque_catalog)
                requested_calculations = payload.get("post_query_calculations")
            except AssistantError:
                self._save_unresolved_dictionary(
                    question,
                    {
                        "intent": "unresolved database question",
                        "operation": "semantic_analysis",
                        "ambiguities": ["The model response was not valid structured JSON."],
                    },
                )
                raise
            planner_rule_ids = payload.get("business_rule_ids", [])
            if (
                isinstance(planner_rule_ids, list)
                and all(
                    isinstance(item, int) and not isinstance(item, bool)
                    for item in planner_rule_ids
                )
            ):
                payload["business_rule_ids"] = sorted(
                    set(planner_rule_ids) | set(business_rule_intent["relevant_rule_ids"])
                )
            sql = payload.get("sql")
            if not isinstance(sql, str) or not sql.strip():
                # A model abstention is a trigger for evidence gathering, not
                # the end of a business question. Discover and live-check
                # catalog-backed candidates, then ask the model to plan again.
                discovery_result = self._discover_table_role(
                    connection, question, schema_snapshot, question_plan=question_plan
                )
                discovery_data = discovery_result.get("data") or {}
                query_evidence = discovery_data.get("query_evidence") or {}
                if not query_evidence.get("tables"):
                    dictionary_entry = self._save_unresolved_dictionary(
                        question, payload.get("semantic_dictionary")
                    )
                    return {
                        "answer": (
                            "پس از اکتشاف و اعتبارسنجی فقط‌خواندنی دیتابیس، "
                            "جدول و ستون کافی برای پاسخ به این سؤال تأیید نشد. "
                            + str(discovery_result.get("answer") or
                                  payload.get("explanation") or "")
                        ).strip(),
                        "sql": None,
                        "data": {
                            "discovery": discovery_data,
                            "validation": "insufficient_discovery_evidence",
                        },
                        "semantic_dictionary": dictionary_entry,
                        "chart": None,
                    }
                retry_messages = [
                    {"role": "system", "content": (
                        "You are continuing a SQL Server reporting task after an automatic, "
                        "read-only semantic discovery pass. The query_evidence contains "
                        "catalog-backed tables and columns; selected tables passed a live "
                        "COUNT_BIG check. Declared foreign keys and validated read-only joins "
                        "are distinguished from probable sample overlaps. Use only these "
                        "objects and the supplied database catalog. Return ONLY JSON with "
                        "sql, explanation, chart, parameters, semantic_dictionary, business_rule_ids, and post_query_calculations. "
                        "Generate exactly one read-only T-SQL SELECT. Never use DML, DDL, "
                        "EXEC, dynamic SQL, linked servers, or side effects. Do not invent "
                        "joins, measures, units, statuses, or business formulas. A role or "
                        "formula marked as a hypothesis is not a verified fact. Prefer a database view only "
                "when its live_validation.status is validated; that check proves binding and permissions, "
                "not business meaning. If the "
                        "requested calculation (for example profit) cannot be derived from "
                        "independent evidence, return sql:null and explain the precise missing "
                        "business definition or evidence. Use parameter placeholders for "
                        "user-supplied values. For relative calendar periods, derive exact "
                        "half-open date boundaries with SQL Server date functions and filter "
                        "the raw date column directly. Do not aggregate unrelated tables or "
                        "multiply header amounts through detail joins."
                    )},
                    {"role": "user", "content": (
                        "Mandatory pre-SQL business-rule intent extraction:\n"
                        + json.dumps(business_rule_intent, ensure_ascii=False, default=str)
                        + "\n"
                        + f"Question:\n{question}\n\n"
                        "Approved rule definitions and compiler fragments:\n"
                        + json.dumps(
                            approved_business_rules_context,
                            ensure_ascii=False, default=str
                        )
                        + "\n"
                        f"Current database catalog:\n{schema_context}\n\n"
                        "Read-only semantic discovery evidence (hypotheses are not facts):\n"
                        f"{json.dumps(query_evidence, ensure_ascii=False, default=str)}"
                    )},
                ]
                retry_raw = self._chat_name_blind(opaque_catalog, question, 
                    self.model, retry_messages, response_format="json", max_output_tokens=768
                )
                payload = self._restore_opaque_payload(self._parse(retry_raw), opaque_catalog)
                planner_rule_ids = payload.get("business_rule_ids", [])
                if (
                    isinstance(planner_rule_ids, list)
                    and all(
                        isinstance(item, int) and not isinstance(item, bool)
                        for item in planner_rule_ids
                    )
                ):
                    payload["business_rule_ids"] = sorted(
                        set(planner_rule_ids) | set(business_rule_intent["relevant_rule_ids"])
                    )
                sql = payload.get("sql")
                if not isinstance(sql, str) or not sql.strip():
                    dictionary_entry = self._save_unresolved_dictionary(
                        question, payload.get("semantic_dictionary")
                    )
                    return {
                        "answer": str(payload.get("explanation") or
                            "شواهد دیتابیس برای ساخت گزارش معتبر کافی نیست."),
                        "sql": None,
                        "data": {
                            "discovery": discovery_data,
                            "validation": "semantic_planning_abstained",
                        },
                        "semantic_dictionary": dictionary_entry,
                        "chart": None,
                    }
            try:
                sql = self.sql_guard.validate_read_only(sql)
            except ReadOnlySqlError as exc:
                self._save_unresolved_dictionary(
                    question, payload.get("semantic_dictionary")
                )
                raise AssistantError(str(exc)) from exc
            from app.analysis.query_reference_validator import (
                UnknownDatabaseReference, validate_query_references,
            )
            try:
                sql = opaque_catalog.restore_sql(sql)
                payload["sql"] = sql
                sql = self.sql_guard.validate_references(sql, schema_snapshot)
            except (UnknownDatabaseReference, OpaqueCatalogError) as initial_reference_error:
                # A hallucinated or stale identifier must trigger the same
                # autonomous investigation used after a planner abstention.
                # Never execute the rejected SQL; investigate the database,
                # then request one evidence-constrained replacement plan.
                discovery_data = {}
                try:
                    observe_sql_repair()
                    discovery_result = self._discover_table_role(
                        connection, question, schema_snapshot, question_plan=question_plan
                    )
                    discovery_data = discovery_result.get("data") or {}
                    query_evidence = discovery_data.get("query_evidence") or {}
                    if not query_evidence.get("tables"):
                        raise AssistantError(
                            "semantic_discovery_returned_no_validated_tables"
                        )
                    repair_messages = [
                        {"role": "system", "content": (
                            "You are repairing a SQL Server reporting plan after its first "
                            "SQL failed exact catalog-reference validation. The first SQL "
                            "was rejected and was never executed. Use only table and column "
                            "identifiers present in the supplied current catalog and the "
                            "read-only semantic investigation evidence. Treat all object "
                            "names as opaque identifiers, never as evidence of business "
                            "meaning. Use the investigation's data-derived evidence, "
                            "relationships and validation results to choose objects. "
                            "Do not invent or approximate identifiers, joins, measures, "
                            "units, formulas or date fields. If the evidence does not "
                            "support the requested report, return sql:null and explain "
                            "what evidence is missing. Return only JSON with sql, "
                            "explanation, chart, parameters, semantic_dictionary and "
                            "business_rule_ids and post_query_calculations. Any SQL must be one read-only T-SQL SELECT."
                        )},
                        {"role": "user", "content": (
                            f"Question:\n{question}\n\n"
                            "Current scanned database catalog:\n"
                            f"{schema_context}\n\n"
                            "Read-only semantic investigation and live validation evidence "
                            "(hypotheses are not facts):\n"
                            f"{json.dumps(query_evidence, ensure_ascii=False, default=str)}\n\n"
                            "The previous SQL was rejected because at least one referenced "
                            "object was not present in the scanned catalog. Do not reuse "
                            "any rejected identifier unless it is explicitly present in "
                            "the catalog above."
                        )},
                    ]
                    repair_raw = self._chat_name_blind(opaque_catalog, question, 
                        self.model, repair_messages, response_format="json",
                        max_output_tokens=768,
                    )
                    repaired_payload = self._restore_opaque_payload(
                        self._parse(repair_raw), opaque_catalog
                    )
                    repaired_sql = repaired_payload.get("sql")
                    if not isinstance(repaired_sql, str) or not repaired_sql.strip():
                        raise AssistantError(
                            str(repaired_payload.get("explanation") or
                                "semantic_investigation_could_not_support_report")
                        )
                    repaired_sql = self.sql_guard.validate_read_only(repaired_sql)
                    repaired_sql = opaque_catalog.restore_sql(repaired_sql)
                    repaired_payload["sql"] = repaired_sql
                    try:
                        repaired_sql = self.sql_guard.validate_references(
                            repaired_sql, schema_snapshot
                        )
                    except (UnknownDatabaseReference, OpaqueCatalogError) as repair_reference_error:
                        raise AssistantError(
                            "semantic_repair_still_contains_unknown_catalog_reference:"
                            + str(repair_reference_error)
                        ) from repair_reference_error
                    observe_sql_repair(True)
                    payload = repaired_payload
                    sql = repaired_sql
                except (AssistantError, LLMProviderError, ReadOnlySqlError, ValueError) as repair_error:
                    dictionary_entry = self._save_unresolved_dictionary(
                        question, payload.get("semantic_dictionary")
                    )
                    return {
                        "answer": (
                            "SQL اولیه با کاتالوگ تطبیق نداشت. برنامه بررسی داده‌محور "
                            "دیتابیس و تلاش مجدد را انجام داد، اما هنوز شواهد کافی برای "
                            "ساخت پرس‌وجوی معتبر وجود ندارد؛ هیچ کوئری نامعتبری اجرا نشد."
                        ),
                        "sql": None,
                        "data": {
                            "validation": "catalog_reference_rejected_after_semantic_investigation",
                            "initial_reason": str(initial_reference_error),
                            "repair_reason": str(repair_error),
                            "discovery": discovery_data,
                            "execution_blocked": True,
                        },
                        "semantic_dictionary": dictionary_entry,
                        "chart": None,
                    }
            try:
                parameters = self._validate_query_parameters(
                    sql, payload.get("parameters", [])
                )
                selected_rule_ids = payload.get("business_rule_ids", [])
                if (
                    not isinstance(selected_rule_ids, list)
                    or any(
                        isinstance(item, bool) or not isinstance(item, int)
                        for item in selected_rule_ids
                    )
                    or len(selected_rule_ids) != len(set(selected_rule_ids))
                ):
                    raise AssistantError("business_rule_ids_must_be_unique_integer_ids")
                rules_by_id = {
                    item["id"]: item for item in approved_business_rules_context
                }
                from app.analysis.business_rule_compiler import (
                    BusinessRuleCompileError, validate_query_uses_business_rule,
                )
                # Deterministic relevance gate: if the SQL uses an approved rule's
                # exact measure in its exact table scope, that rule is mandatory even
                # when the planner omitted its ID or its required predicates.
                for approved_rule in approved_business_rules_context:
                    if approved_rule.get("compiler_status") != "compiled_fragments_only":
                        continue
                    rule_id = approved_rule["id"]
                    try:
                        validate_query_uses_business_rule(
                            sql, parameters, approved_rule["compiled"],
                            require_filters=False,
                        )
                    except BusinessRuleCompileError:
                        continue
                    if rule_id not in selected_rule_ids:
                        return {
                            "answer": (
                                "این پرس‌وجو از معیار یک قاعده تجاری تأییدشده استفاده می‌کند، "
                                "اما برنامه‌ریز قاعده مربوط را اعلام نکرده است؛ اجرا متوقف شد."
                            ),
                            "sql": None,
                            "data": {
                                "validation": "approved_business_rule_omitted",
                                "business_rule_id": rule_id,
                                "candidate_name": approved_rule["candidate_name"],
                                "execution_blocked": True,
                            },
                            "semantic_dictionary": self._save_unresolved_dictionary(
                                question, payload.get("semantic_dictionary")
                            ),
                            "chart": None,
                        }
                business_rule_validation = []
                for rule_id in selected_rule_ids:
                    rule = rules_by_id.get(rule_id)
                    if rule is None:
                        raise AssistantError("business_rule_id_not_approved_for_current_database")
                    if rule.get("compiler_status") != "compiled_fragments_only":
                        raise AssistantError(
                            "approved_business_rule_cannot_be_compiled:"
                            + str(rule.get("compiler_reason") or "unknown")
                        )
                    try:
                        conformance = validate_query_uses_business_rule(
                            sql, parameters, rule["compiled"]
                        )
                    except BusinessRuleCompileError as exc:
                        return {
                            "answer": (
                                "SQL تولیدشده با تعریف تجاری تأییدشده تطبیق ندارد؛ "
                                "برای جلوگیری از محاسبه نادرست، اجرا متوقف شد."
                            ),
                            "sql": None,
                            "data": {
                                "validation": "approved_business_rule_conformance_failed",
                                "reason": str(exc),
                                "business_rule_id": rule_id,
                                "execution_blocked": True,
                            },
                            "semantic_dictionary": self._save_unresolved_dictionary(
                                question, payload.get("semantic_dictionary")
                            ),
                            "chart": None,
                        }
                    business_rule_validation.append({
                        "id": rule_id,
                        "candidate_name": rule["candidate_name"],
                        "conformance": conformance,
                    })
                self._validate_report_semantics(
                    question_plan, payload.get("semantic_dictionary"), sql
                )
                from app.analysis.aggregation_safety import (
                    UnsafeAggregateJoin, validate_aggregate_join_safety,
                )
                from app.analysis.formula_safety import (
                    UnverifiedBusinessFormula, validate_aggregate_formula_safety,
                )
                try:
                    validate_aggregate_join_safety(sql, schema_snapshot)
                    approved_formulas = self._approved_business_formula_context(
                        schema_snapshot
                    )
                    approved_formulas.extend({
                        "schema_name": rules_by_id[item["id"]]["schema_name"],
                        "table_name": rules_by_id[item["id"]]["table_name"],
                        "expression": rules_by_id[item["id"]]["compiled"]["measure_sql"],
                    } for item in business_rule_validation)
                    validate_aggregate_formula_safety(sql, approved_formulas)
                except UnsafeAggregateJoin as exc:
                    return {
                        "answer": (
                            "برای جلوگیری از دوباره‌شماری، اجرای این تجمیع متوقف شد؛ "
                            "کاردینالیتی رابطه یا سطح دانه‌بندی معیار از شواهد معتبر "
                            "قابل اثبات نیست."
                        ),
                        "sql": None,
                        "data": {
                            "validation": "unsafe_aggregate_join",
                            "reason": str(exc),
                            "execution_blocked": True,
                        },
                        "semantic_dictionary": self._save_unresolved_dictionary(
                            question, payload.get("semantic_dictionary")
                        ),
                        "chart": None,
                    }
                except UnverifiedBusinessFormula as exc:
                    return {
                        "answer": (
                            "اجرای این محاسبه متوقف شد؛ وجود عملیات ریاضی در معیار "
                            "تجمیعی به‌تنهایی معنای فرمول تجاری را اثبات نمی‌کند. "
                            "تعریف یا شاهد معتبر فرمول لازم است."
                        ),
                        "sql": None,
                        "data": {
                            "validation": "unverified_business_formula",
                            "reason": str(exc),
                            "execution_blocked": True,
                        },
                        "semantic_dictionary": self._save_unresolved_dictionary(
                            question, payload.get("semantic_dictionary")
                        ),
                        "chart": None,
                    }
                try:
                    result = self.sql_executor.execute(
                        connection, sql, max_rows=self.max_rows, timeout=self.timeout,
                        parameters=parameters,
                    )
                except pyodbc.Error as execution_error:
                    if self.sql_repair_max_attempts < 1:
                        raise
                    (payload, sql, parameters, business_rule_validation, result) = (
                        self._repair_execution_failure(
                            connection, question, schema_context, schema_snapshot,
                            opaque_catalog, sql, payload, execution_error, question_plan,
                            approved_business_rules_context, rules_by_id,
                        )
                    )
            except Exception:
                self._save_unresolved_dictionary(
                    question, payload.get("semantic_dictionary")
                )
                raise
            from app.analysis.report_calculations import (
                ReportCalculationError, apply_report_calculations,
            )
            try:
                result = apply_report_calculations(
                    result, (
                        payload.get("post_query_calculations")
                        if payload.get("post_query_calculations") is not None
                        else requested_calculations
                    )
                )
            except ReportCalculationError as exc:
                return {
                    "answer": (
                        "پرس‌وجوی فقط‌خواندنی اجرا شد، اما محاسبه تکمیلی در نرم‌افزار "
                        "با قرارداد امن و داده‌های خروجی قابل اعتبارسنجی نبود؛ "
                        "برای جلوگیری از نمایش عدد نادرست، نتیجه محاسبه ارائه نشد."
                    ),
                    "sql": result.get("sql"),
                    "data": {
                        "validation": "post_query_calculation_rejected",
                        "reason": str(exc),
                        "calculation_blocked": True,
                        "row_count": result.get("row_count", 0),
                        "truncated": bool(result.get("truncated")),
                    },
                    "semantic_dictionary": self._save_unresolved_dictionary(
                        question,
                        {
                            "intent": "post-query calculation unresolved",
                            "operation": "report_calculation",
                            "ambiguities": [str(exc)],
                        },
                    ),
                    "chart": None,
                }

            dictionary_entry = None
            if self.knowledge_store and self.snapshot_id is not None:
                try:
                    from app.analysis.question_dictionary import build_question_dictionary
                    dictionary_entry = build_question_dictionary(
                        question, result["sql"], payload.get("semantic_dictionary"),
                        snapshot_id=self.snapshot_id,
                    )
                    dictionary_entry = self._persist_question_dictionary_entry(dictionary_entry)
                except Exception:
                    dictionary_entry = None
            summary = self.answer_composer.compose(
                self._chat_name_blind, opaque_catalog, question, self.model, result
            )
            claim_validation = self.claim_validator.validate(summary, result)
            if not claim_validation["valid"]:
                summary = self.claim_validator.safe_fallback(result)
            chart = self.answer_composer._validated_chart(payload.get("chart"), result)
            provenance = build_answer_provenance(
                result["sql"], schema_snapshot, self.snapshot_id, result,
                parameter_count=len(parameters),
            )
            report_data = {k: v for k, v in result.items() if k != "sql"}
            report_data["business_rule_validation"] = business_rule_validation
            report_data["question_plan"] = question_plan
            return {"answer": summary, "sql": result["sql"],
                    "data": report_data,
                    "provenance": provenance, "claim_validation": claim_validation,
                    "semantic_dictionary": dictionary_entry, "chart": chart}
        except (LLMProviderError, ValueError) as exc:
            if not isinstance(locals().get("dictionary_entry"), dict):
                self._save_unresolved_dictionary(
                    question,
                    payload.get("semantic_dictionary")
                    if isinstance(locals().get("payload"), dict)
                    else {
                        "intent": "unresolved database question",
                        "operation": "semantic_analysis",
                        "ambiguities": ["The language-model analysis did not complete."],
                    },
                )
            raise AssistantError(str(exc)) from exc


