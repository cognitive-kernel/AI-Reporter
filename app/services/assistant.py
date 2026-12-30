import json
import re
from datetime import date, datetime
from decimal import Decimal
from numbers import Number
from urllib.parse import urlparse

import sqlglot
from sqlglot import exp

from app.knowledge import SchemaRetriever
from app.analysis.answer_provenance import build_answer_provenance
from app.analysis.opaque_catalog import OpaqueCatalog, OpaqueCatalogError
from app.analysis.claim_validation import safe_result_summary, validate_numeric_claims
from app.analysis.data_profiler import DataProfiler
from app.ollama import OllamaClient, OllamaError
from app.sqlserver.query import execute_select
from app.security import ReadOnlySqlError, validate_read_only_query


class AssistantError(RuntimeError):
    pass


_PERSIAN_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"
)
_PERSIAN_MONTHS = {
    "فروردین": 1,
    "اردیبهشت": 2,
    "خرداد": 3,
    "تیر": 4,
    "مرداد": 5,
    "شهریور": 6,
    "مهر": 7,
    "آبان": 8,
    "آذر": 9,
    "دی": 10,
    "بهمن": 11,
    "اسفند": 12,
}


def _jalali_to_gregorian(year, month, day):
    if not 1 <= month <= 12 or not 1 <= day <= (31 if month <= 6 else 30):
        return None
    if month == 12 and day > 29:
        return None
    adjusted_year = year + 1595
    days = (
        -355668 + 365 * adjusted_year + (adjusted_year // 33) * 8
        + ((adjusted_year % 33 + 3) // 4) + day
    )
    days += (month - 1) * 31 if month < 7 else (month - 7) * 30 + 186
    gregorian_year = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        gregorian_year += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524
        if days >= 365:
            days += 1
    gregorian_year += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gregorian_year += (days - 1) // 365
        days = (days - 1) % 365
    gregorian_day = days + 1
    leap = gregorian_year % 4 == 0 and (
        gregorian_year % 100 != 0 or gregorian_year % 400 == 0
    )
    month_lengths = [31, 29 if leap else 28, 31, 30, 31, 30,
                     31, 31, 30, 31, 30, 31]
    gregorian_month = 1
    while gregorian_month <= 12 and gregorian_day > month_lengths[gregorian_month - 1]:
        gregorian_day -= month_lengths[gregorian_month - 1]
        gregorian_month += 1
    return date(gregorian_year, gregorian_month, gregorian_day).isoformat()


def resolve_persian_dates(question):
    """Expose explicit Jalali dates as exact ISO Gregorian evidence for SQL planning."""
    normalized = str(question or "").translate(_PERSIAN_DIGITS)
    matches = re.findall(
        r"(?<!\d)(1[34]\d{2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{1,2})(?!\d)",
        normalized,
    )
    resolved = []
    for year, month, day in matches:
        gregorian = _jalali_to_gregorian(int(year), int(month), int(day))
        if gregorian:
            item = {"jalali": f"{int(year):04d}/{int(month):02d}/{int(day):02d}",
                    "gregorian": gregorian}
            if item not in resolved:
                resolved.append(item)
    return resolved


def resolve_persian_month_ranges(question):
    """Resolve named Jalali months to half-open Gregorian SQL date ranges."""
    normalized = str(question or "").translate(_PERSIAN_DIGITS)
    normalized = (
        normalized.replace("ي", "ی")
        .replace("ك", "ک")
        .replace("\u200c", " ")
        .replace("ـ", "")
    )
    month_names = "|".join(
        re.escape(name) for name in sorted(_PERSIAN_MONTHS, key=len, reverse=True)
    )
    month_expression = rf"(?:{month_names})"
    patterns = (
        re.compile(
            rf"(?<!\d)(1[34]\d{{2}})\s*(?:سال\s*)?{month_expression}(?:\s*ماه)?(?![\w])"
        ),
        re.compile(
            rf"(?<![\w])(?:ماه\s*)?({month_expression})(?:\s*ماه)?\s*(?:سال\s*)?(1[34]\d{{2}})(?!\d)"
        ),
    )
    resolved = []
    for pattern_index, pattern in enumerate(patterns):
        for match in pattern.finditer(normalized):
            if pattern_index == 0:
                year = int(match.group(1))
                month_name = next(
                    name for name in _PERSIAN_MONTHS
                    if re.search(re.escape(name), match.group(0))
                )
            else:
                month_name = next(
                    name for name in _PERSIAN_MONTHS
                    if re.search(re.escape(name), match.group(1))
                )
                year = int(match.group(2))
            month = _PERSIAN_MONTHS[month_name]
            next_year, next_month = (
                (year + 1, 1) if month == 12 else (year, month + 1)
            )
            start = _jalali_to_gregorian(year, month, 1)
            end = _jalali_to_gregorian(next_year, next_month, 1)
            if not start or not end:
                continue
            item = {
                "jalali_month": f"{year:04d}/{month:02d}",
                "month_name": month_name,
                "gregorian_start": start,
                "gregorian_end_exclusive": end,
                "boundary_semantics": "start_inclusive_end_exclusive",
            }
            if item not in resolved:
                resolved.append(item)
    return resolved


class DatabaseAssistant:
    def __init__(self, ollama: OllamaClient, model: str, max_rows=500, timeout=30, knowledge_store=None, snapshot_id=None, embedding_model=""):
        if not model.strip():
            raise ValueError("An installed Ollama model must be selected")
        self.ollama, self.model = ollama, model
        self.max_rows, self.timeout = max_rows, timeout
        self.knowledge_store, self.snapshot_id = knowledge_store, snapshot_id
        self.embedding_model = str(embedding_model or "").strip()

    def _semantic_map_cache_version(self, snapshot, profile):
        from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
        fallback = f"{SEMANTIC_MAP_VERSION}:{profile.get('method')}"
        if not self.knowledge_store or self.snapshot_id is None:
            return fallback
        source = (snapshot or {}).get("source")
        if not source:
            return fallback
        try:
            index = self.knowledge_store.get_database_index(source)
            if (
                isinstance(index, dict)
                and str(index.get("snapshot_id")) == str(self.snapshot_id)
                and index.get("semantic_map_version")
            ):
                return index["semantic_map_version"]
        except Exception:
            pass
        return fallback

    def _semantic_memory_context(self, source):
        if not self.knowledge_store or not source:
            return []
        corrections = self.knowledge_store.get_semantic_corrections(source, limit=30)
        return [{
            "object_type": item["object_type"],
            "object_key": item["object_key"],
            "confirmed_role": item["confirmed_role"],
            "note": str(item.get("note") or "")[:300],
            "status": "user_confirmed",
        } for item in corrections]

    @staticmethod
    def _data_quality_context(semantic_map, candidate_ids=None, max_tables=20, max_columns=24):
        """Expose bounded sample-quality findings without raw values."""
        semantic_map = semantic_map if isinstance(semantic_map, dict) else {}
        evidence = semantic_map.get("data_quality_evidence") or {}
        allowed = (
            {str(value) for value in candidate_ids if value}
            if candidate_ids is not None else None
        )
        tables = []
        for table in evidence.get("tables", []):
            if not isinstance(table, dict):
                continue
            table_id = str(table.get("table_id") or "")
            if allowed is not None and table_id not in allowed:
                continue
            columns = []
            guidance_by_code = {
                "high_null_ratio": (
                    "Do not impute or discard NULL rows automatically; preserve the denominator "
                    "and disclose missingness."
                ),
                "null_values_present": (
                    "Keep NULL handling explicit; do not silently replace missing values."
                ),
                "empty_text_values": (
                    "Count empty strings separately; convert them to NULL only when their "
                    "business meaning is established."
                ),
                "mixed_text_formats": (
                    "Do not apply one blind cast. Classify formats, parse only unambiguous "
                    "values, and report unparsed rows."
                ),
                "text_encoded_numeric_or_date": (
                    "Validate TRY_CONVERT coverage over the full relevant scope and report "
                    "conversion failures before using the converted value in calculations."
                ),
                "candidate_key": (
                    "Do not use as a join key until full-table uniqueness and relationship "
                    "coverage are validated."
                ),
                "constant_column": (
                    "Do not infer business meaning from a constant sample alone."
                ),
            }
            for column in table.get("columns", [])[:max(1, int(max_columns))]:
                if not isinstance(column, dict):
                    continue
                signals = [
                    signal for signal in column.get("signals", [])[:8]
                    if isinstance(signal, dict)
                ]
                codes = {str(signal.get("code") or "") for signal in signals}
                columns.append({
                    key: column.get(key) for key in (
                        "column", "data_type", "sample_size", "sample_source",
                        "assessment_status", "minimum_required_sample_size",
                        "sample_covers_estimated_table", "assessment_scope",
                        "null_ratio", "distinct_ratio",
                    ) if key in column
                } | {
                    "signals": [
                        {
                            key: signal.get(key) for key in (
                                "code", "severity", "observed_ratio",
                                "observed_distinct_count", "message",
                            ) if key in signal
                        }
                        for signal in signals
                    ],
                    "normalization_guidance": [
                        guidance_by_code[code] for code in sorted(codes)
                        if code in guidance_by_code
                    ],
                })
            tables.append({
                "table_id": table_id,
                "sample_size": table.get("sample_size"),
                "columns": columns,
            })
            if len(tables) >= max(1, min(int(max_tables), 20)):
                break
        return {
            "method": evidence.get("method"),
            "status": evidence.get("status", "not_available"),
            "summary": evidence.get("summary") or {},
            "tables": tables,
            "interpretation": evidence.get("interpretation"),
            "raw_values_disclosed": False,
        }

    @staticmethod
    def _relevant_static_module_evidence(profile_candidates, snapshot, limit=12):
        """Expose bounded SQL module AST evidence to ordinary question planning."""
        candidates = set()
        schemas_by_name = {}
        for table in profile_candidates or []:
            if not isinstance(table, dict):
                continue
            schema = str(table.get("schema") or table.get("schema_name") or "").casefold()
            name = str(table.get("table") or table.get("table_name") or "").casefold()
            if schema and name:
                candidates.add((schema, name))
                schemas_by_name.setdefault(name, set()).add(schema)

        modules = ((snapshot or {}).get("module_analysis") or {}).get("modules", [])
        live_results = ((snapshot or {}).get("module_live_validation") or {}).get("results", [])
        live_validation = {
            (str(item.get("schema") or "").casefold(),
             str(item.get("name") or "").casefold()): {
                "status": item.get("status"),
                "method": item.get("method"),
                "error_type": item.get("error_type"),
            }
            for item in live_results if isinstance(item, dict)
        }
        relevant = []
        for module in modules:
            if not isinstance(module, dict) or module.get("parse_status") != "parsed":
                continue
            references = set()
            for item in module.get("tables", []):
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").casefold()
                schema = str(item.get("schema") or "").casefold()
                if not schema:
                    matching = schemas_by_name.get(name, set())
                    if len(matching) != 1:
                        continue
                    schema = next(iter(matching))
                references.add((schema, name))

            dependencies = module.get("catalog_dependencies") or []
            dependency_refs = {
                (str(item.get("schema") or "").casefold(),
                 str(item.get("object") or "").casefold())
                for item in dependencies
                if isinstance(item, dict)
                and not item.get("database") and not item.get("server")
                and item.get("schema") and item.get("object")
            }
            if not ((references | dependency_refs) & candidates):
                continue

            relevant.append({
                key: module.get(key) for key in (
                    "schema", "name", "type_desc", "definition_status",
                    "parse_status", "tables", "columns", "functions",
                ) if module.get(key) is not None
            } | {
                "projections": (module.get("projections") or [])[:20],
                "join_evidence": (module.get("join_evidence") or [])[:20],
                "catalog_dependencies": dependencies[:20],
                "live_validation": live_validation.get(
                    (str(module.get("schema") or "").casefold(),
                     str(module.get("name") or "").casefold()),
                    {"status": "not_checked"},
                ),
                "evidence_status": "live_binding_check_is_not_business_semantic_validation",
            })
            if len(relevant) >= max(1, min(int(limit), 20)):
                break
        return {
            "module_count": len(relevant),
            "modules": relevant,
            "limitations": [
                "Static SQL definitions are evidence of implemented logic, not proof of runtime results or business meaning.",
                "Dynamic SQL, hidden definitions, unresolved references and external dependencies may be absent.",
            ],
        }

    def _approved_business_formula_context(self, snapshot):
        """Load only explicitly confirmed formulas matching the current catalog."""
        source = (snapshot or {}).get("source")
        if not self.knowledge_store or not source:
            return []
        try:
            from app.analysis.formula_registry import formula_fingerprint
            fingerprint = formula_fingerprint(snapshot)
            return self.knowledge_store.get_business_formulas(source, fingerprint, limit=100)
        except (TypeError, ValueError):
            return []

    def _approved_business_rule_context(self, snapshot):
        """Load only user-approved DSL rules for this database and exact schema."""
        source = (snapshot or {}).get("source")
        if not self.knowledge_store or not source:
            return []
        try:
            from app.analysis.formula_registry import formula_fingerprint
            fingerprint = formula_fingerprint(snapshot)
            candidates = self.knowledge_store.get_business_rule_candidates(
                source, fingerprint, statuses=("approved",), limit=20
            )
            return [{
                "id": item["id"],
                "candidate_name": item["candidate_name"],
                "schema_name": item["schema_name"],
                "table_name": item["table_name"],
                "definition": item["definition"],
                "version": item["version"],
                "status": item["status"],
                "approved_by": item["approved_by"],
                "evidence": {
                    "method": (item.get("evidence") or {}).get("method"),
                    "sources": (item.get("evidence") or {}).get("sources", []),
                    "referenced_columns": (item.get("evidence") or {}).get("referenced_columns", []),
                    "limitations": (item.get("evidence") or {}).get("limitations", []),
                },
            } for item in candidates]
        except (AttributeError, TypeError, ValueError):
            return []

    def _compiled_approved_business_rule_context(
        self, snapshot, effective_date_range=None
    ):
        """Attach deterministic SQL fragments to approved rules without enabling execution."""
        from app.analysis.business_rule_compiler import (
            BusinessRuleCompileError, compile_business_rule,
        )

        catalog = (snapshot or {}).get("catalog") or {}
        columns = catalog.get("columns") or []
        objects = (catalog.get("objects") or []) + (catalog.get("table_details") or [])
        compiled_rules = self._approved_business_rule_context(snapshot)
        for rule in compiled_rules:
            scope = rule.get("definition", {}).get("scope") or {}
            available_columns = {
                str(item.get("column_name")): str(item.get("data_type") or "")
                for item in columns
                if isinstance(item, dict)
                and str(item.get("schema_name") or "").casefold()
                    == str(scope.get("schema") or "").casefold()
                and str(item.get("object_name") or item.get("table_name") or "").casefold()
                    == str(scope.get("table") or "").casefold()
                and item.get("column_name")
            }
            try:
                if not available_columns:
                    raise BusinessRuleCompileError(
                        "business_rule_scope_columns_missing_from_snapshot"
                    )
                rule["compiled"] = compile_business_rule(
                    rule["definition"], available_columns,
                    catalog_objects=objects or None,
                    effective_date_range=(
                        effective_date_range
                        if rule["definition"].get("effective_date") else None
                    ),
                )
                rule["compiler_status"] = "compiled_fragments_only"
            except (BusinessRuleCompileError, TypeError, ValueError) as exc:
                rule["compiled"] = None
                rule["compiler_status"] = "blocked"
                rule["compiler_reason"] = str(exc)[:160]
        return compiled_rules

    def _persist_question_dictionary_entry(self, entry):
        """Persist one bounded, snapshot-scoped semantic entry."""
        if not self.knowledge_store or self.snapshot_id is None or not isinstance(entry, dict):
            return None
        try:
            index = self.knowledge_store.get_cached_analysis(
                self.snapshot_id, "question_dictionary", "recent"
            ) or []
            previous = next((
                item for item in index
                if isinstance(item, dict)
                and item.get("question_fingerprint") == entry.get("question_fingerprint")
            ), None)
            if (
                previous
                and previous.get("evidence_status") == "query_references_validated_against_snapshot"
                and entry.get("evidence_status") == "insufficient_evidence"
            ):
                return previous
            index = [
                item for item in index
                if not isinstance(item, dict)
                or item.get("question_fingerprint") != entry.get("question_fingerprint")
            ]
            index.insert(0, entry)
            self.knowledge_store.save_cached_analysis(
                self.snapshot_id, "question_dictionary", "recent", index[:100]
            )
            return entry
        except Exception:
            # Dictionary maintenance is auxiliary and must not break a valid answer.
            return None

    def _save_discovery_dictionary(self, question, analysis, profile):
        if not self.knowledge_store or self.snapshot_id is None:
            return None
        try:
            from app.analysis.question_dictionary import build_discovery_dictionary
            entry = build_discovery_dictionary(
                question, analysis, profile, snapshot_id=self.snapshot_id
            )
            return self._persist_question_dictionary_entry(entry)
        except Exception:
            return None

    def _save_unresolved_dictionary(self, question, semantic_dictionary=None):
        if not self.knowledge_store or self.snapshot_id is None:
            return None
        try:
            from app.analysis.question_dictionary import build_unresolved_dictionary
            entry = build_unresolved_dictionary(
                question, semantic_dictionary, snapshot_id=self.snapshot_id
            )
            return self._persist_question_dictionary_entry(entry)
        except Exception:
            return None


    def _augment_profile_candidates_with_embeddings(
        self, profile, question, candidates, limit=30
    ):
        """Add snapshot-scoped dense-retrieval candidates without replacing evidence ranks."""
        if (
            not self.embedding_model
            or not callable(getattr(self.ollama, "embed", None))
            or not self.knowledge_store
            or self.snapshot_id is None
        ):
            return candidates
        try:
            from app.analysis.semantic_embedding_retrieval import (
                rank_profile_tables_by_embedding,
            )
            embedded_candidates = rank_profile_tables_by_embedding(
                profile, question, self.ollama, self.embedding_model,
                self.knowledge_store, self.snapshot_id, limit=limit,
            )
        except (OllamaError, ValueError, TypeError):
            # Dense retrieval is an optional recall signal. Existing retrieval
            # remains usable if the embedding endpoint or cache is unavailable.
            return candidates

        existing_ids = {
            str(item.get("table_id")) for item in candidates
            if isinstance(item, dict) and item.get("table_id")
        }
        for candidate in embedded_candidates:
            table_id = str(candidate.get("table_id") or "")
            if table_id and table_id not in existing_ids:
                candidates.append(candidate)
                existing_ids.add(table_id)
        return candidates

    def _chat_name_blind(self, opaque_catalog, question, model, messages, **kwargs):
        """Remove catalog identifiers from every model-bound message."""
        safe_messages = []
        for message in messages:
            copied = dict(message)
            # Static system instructions contain no catalog data. Every
            # model-bound user/context message is sanitized, including nested
            # dictionary keys and the user's question if it names a real object.
            if copied.get("role") != "system":
                # Keep the Ollama message envelope keys intact even if a real
                # catalog object happens to be named "role" or "content".
                copied["content"] = opaque_catalog.anonymize(copied.get("content"))
                for key in list(copied):
                    if key in {"role", "content"}:
                        continue
                    safe_key = opaque_catalog.anonymize(key) if isinstance(key, str) else key
                    safe_value = opaque_catalog.anonymize(copied[key])
                    if safe_key != key:
                        del copied[key]
                    copied[safe_key] = safe_value
            safe_messages.append(copied)
        return self.ollama.chat(model, safe_messages, **kwargs)

    @staticmethod
    def _restore_opaque_text(value, opaque_catalog):
        if isinstance(value, dict):
            return {
                key: DatabaseAssistant._restore_opaque_text(item, opaque_catalog)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [
                DatabaseAssistant._restore_opaque_text(item, opaque_catalog)
                for item in value
            ]
        if isinstance(value, str):
            return opaque_catalog.restore_text(value)
        return value

    @staticmethod
    def _restore_opaque_payload(payload, opaque_catalog):
        for key in ("explanation", "semantic_dictionary", "chart"):
            if key in payload:
                payload[key] = DatabaseAssistant._restore_opaque_text(
                    payload[key], opaque_catalog
                )
        return payload


    def _plan_question(self, question, schema_context, snapshot, profile,
                       profile_candidates, opaque_catalog):
        from app.services.question_planner import (
            CATALOG_COLLECTIONS, QuestionPlanError,
            build_question_plan_messages, parse_question_plan,
        )

        catalog = (snapshot or {}).get("catalog") or {}
        semantic_map_context = {}
        if profile and self.knowledge_store and self.snapshot_id is not None:
            try:
                semantic_map_version = self._semantic_map_cache_version(snapshot, profile)
                semantic_map = self.knowledge_store.get_cached_analysis(
                    self.snapshot_id, "semantic_map", semantic_map_version
                )
                if isinstance(semantic_map, dict):
                    candidate_ids = {
                        str(item.get("table_id")) for item in profile_candidates
                        if item.get("table_id")
                    }
                    evidence_items = []
                    for area in (
                        "business_concept_evidence",
                        "structural_role_evidence",
                        "data_shape_evidence",
                        "document_lifecycle_evidence",
                    ):
                        evidence = semantic_map.get(area) or {}
                        hypotheses = (
                            evidence.get("hypotheses")
                            or evidence.get("candidates")
                            or []
                        )
                        for item in hypotheses:
                            if not isinstance(item, dict):
                                continue
                            if str(item.get("table_id") or "") not in candidate_ids:
                                continue
                            evidence_items.append({
                                key: item.get(key) for key in (
                                    "table_id", "role", "concept", "candidate_role",
                                    "confidence", "confidence_score",
                                    "status_columns", "categorical_state_candidate_columns",
                                ) if item.get(key) is not None
                            })
                    semantic_map_context = {
                        "data_quality": self._data_quality_context(
                            semantic_map, candidate_ids,
                        ),
                        "summary": {
                            "table_count": semantic_map.get("table_count", 0),
                            "relationship_count": semantic_map.get("data_relationship_count", 0),
                            "business_hypothesis_count": (
                                semantic_map.get("business_concept_evidence") or {}
                            ).get("hypothesis_count", 0),
                            "structural_hypothesis_count": (
                                semantic_map.get("structural_role_evidence") or {}
                            ).get("hypothesis_count", 0),
                            "data_shape_hypothesis_count": (
                                semantic_map.get("data_shape_evidence") or {}
                            ).get("hypothesis_count", 0),
                        },
                        "candidate_hypotheses": evidence_items[:40],
                    }
            except Exception:
                semantic_map_context = {}

        context = {
            "semantic_map_evidence": semantic_map_context,
            "catalog_summary": (snapshot or {}).get("catalog_summary") or {},
            "catalog_area_counts": {
                key: len(value) for key, value in catalog.items()
                if isinstance(value, list)
            },
            "unavailable_catalog_areas": [
                str(item.get("area")) for item in (snapshot or {}).get("unavailable", [])
                if isinstance(item, dict) and item.get("area")
            ],
            "available_catalog_collections": sorted(CATALOG_COLLECTIONS),
            "schema_context": schema_context,
            "profile_summary": {
                "profile_scope": (profile or {}).get("profile_scope"),
                "profiled_table_count": (profile or {}).get("profiled_table_count", 0),
                "total_table_count": (profile or {}).get("total_table_count", 0),
                "failed_table_count": (profile or {}).get("failed_table_count", 0),
                "truncated": bool((profile or {}).get("truncated")),
                "relationship_coverage": (
                    ((profile or {}).get("data_relationships") or {}).get(
                        "relationship_coverage"
                    ) or {"complete": True, "status": "not_reported"}
                ),
            },
            "profile_candidates": self._model_safe_profile_candidates(
                profile_candidates,
                allow_value_terms=self._ollama_endpoint_is_loopback(self.ollama),
            ),
        }
        messages = build_question_plan_messages(question, context)
        raw = self._chat_name_blind(
            opaque_catalog,
            question,
            self.model,
            messages,
            response_format="json",
            max_output_tokens=512,
        )
        try:
            return parse_question_plan(self._parse_json_object(raw))
        except (AssistantError, QuestionPlanError) as exc:
            repair_messages = messages + [
                {"role": "assistant", "content": str(raw)[:4000]},
                {
                    "role": "user",
                    "content": (
                        "The previous response did not satisfy the required JSON contract. "
                        f"Validation feedback: {type(exc).__name__}: {str(exc)[:240]}. "
                        "Repair it and return exactly one valid JSON object with every required "
                        "key and allowed value. Do not add markdown, explanation, SQL, or "
                        "unrequested fields. Re-evaluate the same question using only the "
                        "supplied database evidence."
                    ),
                },
            ]
            repaired = self._chat_name_blind(
                opaque_catalog,
                question,
                self.model,
                repair_messages,
                response_format="json",
                max_output_tokens=512,
            )
            return parse_question_plan(self._parse_json_object(repaired))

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
            return {
                "answer": catalog_result["answer"],
                "sql": None,
                "data": {
                    "catalog_query": catalog_result["data"],
                    "status": catalog_result["status"],
                    "question_plan": question_plan,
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
                from app.analysis.semantic_map import build_semantic_map
                semantic_map_version = self._semantic_map_cache_version(schema_snapshot, profile)
                semantic_map = (
                    self.knowledge_store.get_cached_analysis(
                        self.snapshot_id, "semantic_map", semantic_map_version
                    )
                    if self.knowledge_store and self.snapshot_id is not None else None
                )
                if semantic_map is None:
                    semantic_map = build_semantic_map(profile, schema_snapshot)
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
                context_payload["data_quality_evidence"] = (
                    self._data_quality_context(semantic_map, candidate_ids)
                )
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
            except (BusinessRuleIntentError, OllamaError, ValueError) as exc:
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

        messages = [
            {"role": "system", "content": (
                "You are an expert SQL Server database analyst and reporting assistant. "
                "Return ONLY JSON with keys sql, explanation, chart, parameters, semantic_dictionary, and business_rule_ids. "
                "semantic_dictionary must contain intent, concepts, operation, measures, dimensions, "
                "formula_components, evidence_requirements, ambiguities, and descriptor objects named unit, currency, scale, time_grain, and measure_grain. The operation must use one of: unknown, lookup, list, count, sum, average, minimum, maximum, grouped_count, grouped_sum, grouped_average, distribution, trend, comparison, existence, scalar. It must agree with the model-selected question plan; never replace a requested aggregate with a different operation. Each descriptor must be an object with a concise value; never set validated=true because only independent database evidence or explicit business-owner confirmation can validate it. Use open-vocabulary natural "
                "concept descriptions; do not restrict concepts to a predefined business taxonomy or require "
                "question words to match schema words. Formula components are hypotheses, not confirmed rules. "
                "Do not include literal filter values, personal identifiers, credentials or raw sampled values "
                "in the dictionary. It describes the user's requested meaning, not verified business facts. "
                "Database-independent scalar requests, including constants, arithmetic, literal values, "
                "and simple scalar functions, do not require any catalog table or column. For these requests, "
                "generate one SELECT expression without a FROM clause and use the requested output alias. "
                "Never return sql:null solely because no database object is needed or no table matches a scalar request. "
                "Catalog evidence is mandatory only for references to stored database objects; every such table and "
                "column must still come from the supplied snapshot and pass catalog validation. "
                "sql must be exactly "
                "one read-only T-SQL SELECT query. Never use DML, DDL, EXEC, stored procedures, "
                "SELECT INTO, dynamic SQL, OPENROWSET, OPENQUERY, linked servers, sequence "
                "advancement, or side effects. Use only objects and columns present in the "
                "supplied catalog and database_wide_data_profile. The profile contains " 
                "column names, SQL types and aggregate sample shapes, not raw cell values. " 
                "Interpret the user request semantically; do not require its vocabulary to match schema or column names. " 
                "Infer the requested operation from the question and compare all supplied structural, type, distribution, " 
                "sample-shape, lifecycle and relationship evidence. Treat names as optional clues, never as prerequisites. " 
                "Do not assign business meaning from a numeric/date shape alone; if independent evidence is insufficient, "
                "return an explicit uncertainty instead of inventing a mapping. "
                "The semantic-map role hypotheses are candidate evidence only, not verified business facts. "
                "If relationship_coverage.complete is false, the relationship inventory is partial; "
                "never infer that an absent cross-scope relationship does not exist. "
                "Document lifecycle hypotheses may be derived from explicit role labels or name-independent date/number/relationship and low-cardinality shapes. "
                "A low-cardinality field is only a possible state field; it may instead be a type, category or flag. "
                "Never infer a state label or transition order from its column name, sample role or category count alone. "
                "For lifecycle questions, use live_document_lifecycle_status_evidence when present as bounded grouped counts of actual status values; these are current observed frequencies, not a transition history. "
                "A min/max date is only a bound on the selected date column and must not be described as a status-change timestamp unless the column is independently validated as an event time. "
                "State the scan coverage and disclose omitted/redacted categories or truncation. Never turn partial coverage into a negative claim. "
                "Only claim transition order when a stable document key and event-time ordering are independently supported; otherwise report that transition order is unverified. "
                "The on-demand status-label evidence is transient for this answer and must not be copied into persistent semantic memory. "
                "Use static_sql_module_evidence to inspect visible View/Procedure projections, aliases, calculations, CASE logic, and joins that may already encode the requested metric. Prefer a relevant database-defined view only when its live_validation.status is validated; a failed or unchecked view is not a verified source. The live check uses SELECT TOP (0) and proves SQL Server binding/permissions only, not returned data or business meaning. Treat static AST and live binding as evidence, not proof of business semantics. Hidden definitions and dynamic SQL are explicit coverage limitations. " 
                "Compare their evidence with the actual candidate profiles and relationship paths; do not copy a "
                "role label as the answer without independent support. " 
                "Use it to identify likely business tables and measure columns. Treat sampled-value links as "
                "probabilistic evidence, not declared foreign keys. Treat data_quality_evidence as "
                "sample-based investigation signals, not proof of invalid records. Never silently "
                "drop rows or rewrite values because of a sample warning. If a text-to-number or "
                "text-to-date conversion is needed, validate conversion coverage over the full "
                "relevant scope and report invalid/unconverted counts; do not hide them with a "
                "WHERE filter. When evidence is insufficient, disclose the limitation or clarify. "
                "When names do not match, use "
                "structural profile evidence and sampled links; never choose arbitrary first tables. "
                "Apply user-confirmed semantic corrections only to the exact database objects they identify. "
                "user_approved_business_rules contains explicit owner-approved DSL definitions scoped to this exact schema fingerprint. "
                "Use these rules as user-approved business definitions when relevant, but preserve their effective-date and status conditions exactly. A unit or currency code of 'unspecified' remains unknown and must never be treated as a verified descriptor. Approval does not validate missing unit, currency, time-grain or measure-grain evidence. "
                "They remain non-executable semantic definitions: translate them only into catalog-validated read-only SQL, and do not claim that the DSL itself was executed or independently proves business truth. "
                "For every approved DSL rule actually used, include its exact integer id in business_rule_ids. "
                "A rule with compiler_status blocked must not be used; if its missing semantics are required, abstain with sql:null. "
                "Compiled fragments are authoritative for that rule's measure and required filters; preserve them exactly. "
                "Verify joins and filters against catalog relationships. If the catalog "
                "does not support the question, return "
                "{\"sql\":null,\"explanation\":\"Insufficient schema information\","
                "\"chart\":null}. Do not invent table or column names. Never request "
                "credentials or expose secrets. Support questions about database structure, "
                "schemas, tables, views, columns, data types, keys, constraints, indexes, "
                "relationships, procedures, functions, triggers, permissions, and actual "
                "stored data. For totals, counts, sums, averages or grouped summaries, "
                "perform the aggregation in SQL with COUNT/SUM/AVG and GROUP BY when needed; "
                "never fetch TOP rows and calculate totals in the model or application. "
                "For explicit Jalali dates, use the resolved Gregorian ISO dates supplied in the user context. "
                "For named Persian calendar months, use the resolved Gregorian half-open range: "
                "date_column >= gregorian_start AND date_column < gregorian_end_exclusive. "
                "For today/امروز, this month/این ماه or this year/امسال, use SQL Server date-range boundaries with "
                "GETDATE, DATEADD and DATEFROMPARTS; compare the date column directly and do not "
                "wrap the indexed date column in CAST or CONVERT. Order time-series results by date. "
                "Bind every user-supplied filter value with a ? placeholder and return its value in "
                "parameters in exact placeholder order; never interpolate user text into SQL. "
                "Use an empty parameters array when no placeholders are present. "
                "Prior semantic question dictionary entries are reusable hints only. Reuse an entry only when "
                "the current request has the same meaning and its referenced objects remain in the supplied "
                "current snapshot evidence; never copy an old SQL statement or assume old results are current. "
                "For chart/report requests, chart may be an object with "
                "type (bar, line, pie, doughnut, area, or scatter), title, x_key, and y_key using exact result column "
                "names; otherwise chart must be null. Choose a chart only when result columns "
                "support it. Do not return Markdown or prose outside JSON."
            )},
            {"role": "user", "content": (
                f"Database catalog JSON:\n{schema_context}\n\n"
                f"document_lifecycle_hypotheses JSON (unverified hypotheses): "
                f"{json.dumps(lifecycle_hypotheses_context, ensure_ascii=False, default=str)}\n\n"
                f"Live grouped lifecycle status evidence JSON (transient; not transition history): "
                f"{json.dumps(live_status_context, ensure_ascii=False, default=str)}\n\n"
                f"Resolved Jalali date context (use exact Gregorian dates and half-open month ranges shown): "
                f"{json.dumps(resolved_date_context, ensure_ascii=False)}\n\n"
                f"Question:\n{question}\n\n"
                "Prior semantic dictionary entries (hints, not facts): "
                f"{json.dumps((json.loads(schema_context).get('prior_semantic_question_dictionary', [])), ensure_ascii=False)}"
            )}
        ]
        messages.append({
            "role": "user",
            "content": (
                "Model-selected semantic question plan (this is the routing decision; "
                "do not change the requested operation):\n"
                + json.dumps(question_plan, ensure_ascii=False, default=str)
            ),
        })
        if business_rule_intent["rules"]:
            messages.append({
                "role": "user",
                "content": (
                    "Independent pre-SQL semantic intent extraction. These relevant approved "
                    "rule IDs are mandatory for this question; preserve their measures and "
                    "conditions exactly. If SQL cannot conform, abstain instead of substituting "
                    "another measure. Classification evidence is not proof of business truth:\\n"
                    + json.dumps(business_rule_intent, ensure_ascii=False, default=str)
                ),
            })
        if approved_business_rules_context:
            messages.append({
                "role": "user",
                "content": (
                    "Approved business-rule definitions and deterministic compiler output "
                    "(use only when relevant; include exact ids in business_rule_ids):\n"
                    + json.dumps(
                        approved_business_rules_context, ensure_ascii=False, default=str
                    )
                ),
            })
        # Keep lifecycle evidence in its own bounded message. It must remain visible
        # to the planner even when the catalog context is compacted or rewritten.
        if lifecycle_hypotheses_context or live_status_context is not None:
            messages.append({
                "role": "user",
                "content": (
                    "Independent document lifecycle evidence (unverified hypotheses; "
                    "status frequencies are not transition history):\\n"
                    "document_lifecycle_hypotheses JSON: "
                    f"{json.dumps(lifecycle_hypotheses_context, ensure_ascii=False, default=str)}\\n"
                    "live_document_lifecycle_status_evidence JSON: "
                    f"{json.dumps(live_status_context, ensure_ascii=False, default=str)}\\n"
                    "Transition order is unverified unless independently validated."
                ),
            })
        try:
            raw = self._chat_name_blind(opaque_catalog, question, self.model, messages, response_format="json", max_output_tokens=768)
            try:
                payload = self._restore_opaque_payload(self._parse(raw), opaque_catalog)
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
                        "sql, explanation, chart, parameters, semantic_dictionary, and business_rule_ids. "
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
                        "Mandatory pre-SQL business-rule intent extraction:\\n"
                        + json.dumps(business_rule_intent, ensure_ascii=False, default=str)
                        + "\\n"
                        + f"Question:\n{question}\n\n"
                        "Approved rule definitions and compiler fragments:\\n"
                        + json.dumps(
                            approved_business_rules_context,
                            ensure_ascii=False, default=str
                        )
                        + "\\n"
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
                sql = validate_read_only_query(sql)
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
                sql = validate_query_references(sql, schema_snapshot)
            except (UnknownDatabaseReference, OpaqueCatalogError) as initial_reference_error:
                # A hallucinated or stale identifier must trigger the same
                # autonomous investigation used after a planner abstention.
                # Never execute the rejected SQL; investigate the database,
                # then request one evidence-constrained replacement plan.
                discovery_data = {}
                try:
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
                            "business_rule_ids. Any SQL must be one read-only T-SQL SELECT."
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
                    repaired_sql = validate_read_only_query(repaired_sql)
                    repaired_sql = opaque_catalog.restore_sql(repaired_sql)
                    repaired_payload["sql"] = repaired_sql
                    try:
                        repaired_sql = validate_query_references(
                            repaired_sql, schema_snapshot
                        )
                    except (UnknownDatabaseReference, OpaqueCatalogError) as repair_reference_error:
                        raise AssistantError(
                            "semantic_repair_still_contains_unknown_catalog_reference:"
                            + str(repair_reference_error)
                        ) from repair_reference_error
                    payload = repaired_payload
                    sql = repaired_sql
                except (AssistantError, OllamaError, ReadOnlySqlError, ValueError) as repair_error:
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
                result = execute_select(
                    connection, sql, self.max_rows, self.timeout, parameters=parameters
                )
            except Exception:
                self._save_unresolved_dictionary(
                    question, payload.get("semantic_dictionary")
                )
                raise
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
            summary = self._chat_name_blind(opaque_catalog, question, self.model, [
                {"role": "system", "content": (
                    "Write a clear database report answering the user's question using only "
                    "the supplied query result. Include meaningful totals, comparisons, units, "
                    "and caveats when supported. If no rows are returned, say so. If the "
                    "result is truncated, explicitly state that the displayed rows are limited and "
                    "do not present them as complete totals. Do not infer facts absent from the result. "
                    "Respond in the language of the question."
                )},
                {"role": "user", "content": (
                    f"Question: {question}\nResult JSON: "
                    f"{json.dumps(result, ensure_ascii=False, default=str)[:20000]}"
                )}
            ], max_output_tokens=384)
            summary = opaque_catalog.restore_text(summary)
            claim_validation = validate_numeric_claims(summary, result)
            if not claim_validation["valid"]:
                summary = safe_result_summary(result)
            chart = self._validated_chart(payload.get("chart"), result)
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
        except (OllamaError, ValueError) as exc:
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

    @staticmethod
    def _discovery_candidate_limit(profile):
        """Scale detailed semantic candidates with database size under a hard budget."""
        total = int(
            (profile or {}).get("total_table_count")
            or len((profile or {}).get("tables", []))
        )
        return min(32, max(12, 8 + max(0, total) // 50))

    @staticmethod
    def _rank_profile_tables(profile, question=None, limit=12):
        """Rank tables from database evidence, independently of question vocabulary."""
        links = (profile.get("data_relationships") or {}).get("relationships", [])
        link_counts, neighbors = {}, {}
        for link in links:
            source, target = link.get("from_table_id"), link.get("to_table_id")
            if source:
                link_counts[source] = link_counts.get(source, 0) + 1
            if target:
                link_counts[target] = link_counts.get(target, 0) + 1
            if source and target:
                neighbors.setdefault(source, set()).add(target)
                neighbors.setdefault(target, set()).add(source)

        date_types = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset"}
        numeric_types = {"tinyint", "smallint", "int", "bigint", "decimal", "numeric",
                         "money", "smallmoney", "float", "real"}
        text_types = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}
        # Business meaning is never ranked from schema, table, or column names.
        # Identifiers are retained only for catalog lookup and SQL construction.
        ranked, by_id = [], {}
        for table in profile.get("tables", []):
            table_id = table.get("table_id")
            if not table_id:
                continue
            by_id[table_id] = table
            columns = table.get("columns", [])
            date_count = sum(
                str(c.get("data_type") or "").casefold() in date_types
                or bool({"date", "date_like"} & set((c.get("sample_value_kinds") or {}).keys()))
                for c in columns
            )
            numeric_count = sum(
                str(c.get("data_type") or "").casefold() in numeric_types
                or bool({"numeric", "numeric_like"} & set((c.get("sample_value_kinds") or {}).keys()))
                for c in columns
            )
            text_count = sum(str(c.get("data_type") or "").casefold() in text_types for c in columns)
            high_cardinality = sum(
                (c.get("sample_distinct_ratio") or 0) >= 0.8
                and (c.get("sample_distinct_count") or 0) >= 3 for c in columns
            )
            populated = sum(int(c.get("sample_non_null_count") or 0) > 0 for c in columns)
            sampled_links = link_counts.get(table_id, 0)
            declared_links = int(table.get("relationship_count") or 0)
            evidence = {
                "date_columns": date_count, "numeric_columns": numeric_count,
                "text_columns": text_count, "high_cardinality_columns": high_cardinality,
                "populated_columns": populated, "sampled_relationships": sampled_links,
                "declared_relationships": declared_links,
                "sampled_rows": int(table.get("sampled_rows") or 0),
                "profiling_error": bool(table.get("profiling_error")),
            }
            score = (
                min(date_count, 4) * 3 + min(numeric_count, 8) * 3
                + min(text_count, 8) + min(high_cardinality, 5) * 2
                + min(populated, 12) + min(sampled_links, 8) * 4
                + min(declared_links, 8) * 3
                + min(int(table.get("sampled_rows") or 0), 8)
            )
            if table.get("profiling_error"):
                score = 0
            has_substantive_shape = bool(
                date_count or numeric_count or high_cardinality
                or sampled_links or declared_links
            )
            if score and has_substantive_shape:
                evidence["structural_score"] = score
                ranked.append((score, evidence, table))

        ranked.sort(key=lambda item: (
            item[0], item[2].get("relationship_count", 0),
            item[2].get("approximate_row_count") or 0,
            str(item[2].get("table_id") or ""),
        ), reverse=True)
        selected = ranked[:max(1, int(limit))]
        selected_ids = {item[2]["table_id"] for item in selected}
        for _, _, table in selected:
            selected_ids.update(neighbors.get(table["table_id"], set()))

        results = []
        for table_id in selected_ids:
            table = by_id.get(table_id)
            if table is None:
                continue
            evidence = next(
                (item[1] for item in ranked if item[2].get("table_id") == table_id),
                {"sampled_relationships": link_counts.get(table_id, 0),
                 "connected_to_selected_candidate": True},
            )
            results.append({
                **table, "retrieval_method": "structural_profile_and_relationship_graph",
                "retrieval_evidence": evidence, "columns": table.get("columns", [])[:25],
            })
        results.sort(key=lambda item: (
            item["retrieval_evidence"].get("structural_score", 0),
            item["retrieval_evidence"].get("sampled_relationships", 0),
            item["retrieval_evidence"].get("declared_relationships", 0),
            item.get("table_id", ""),
        ), reverse=True)
        return results

    @staticmethod
    def _name_blind_discovery_question(question, profile):
        """Remove catalog identifiers from discovery text before any model call.

        Qualified references are mapped to opaque table IDs. Unqualified names
        are mapped only when unique; ambiguous identifiers are redacted rather
        than arbitrarily associated with an object.
        """
        import re

        replacements = {}
        table_names = {}
        column_names = {}
        schema_names = set()

        for table in (profile or {}).get("tables", []):
            if not isinstance(table, dict):
                continue
            table_id = str(table.get("table_id") or "")
            schema = str(table.get("schema") or "")
            name = str(table.get("table") or "")
            if not table_id:
                continue
            if schema:
                schema_names.add(schema)
            if name:
                table_names.setdefault(name.casefold(), set()).add(table_id)
            if schema and name:
                qualified = f"{schema}.{name}"
                replacements[qualified.casefold()] = table_id
                replacements[f"[{schema}].[{name}]".casefold()] = table_id
                replacements[f"[{schema}].{name}".casefold()] = table_id
                replacements[f"{schema}.[{name}]".casefold()] = table_id

            for index, column in enumerate(table.get("columns") or [], start=1):
                if not isinstance(column, dict):
                    continue
                column_name = str(
                    column.get("column") or column.get("column_name") or ""
                )
                if column_name:
                    column_names.setdefault(column_name.casefold(), set()).add(
                        f"{table_id}:C{index:04d}"
                    )

        for name in set(table_names) | set(column_names):
            table_ids = table_names.get(name, set())
            column_ids = column_names.get(name, set())
            if table_ids and column_ids:
                replacements[name] = "[AMBIGUOUS_OBJECT_IDENTIFIER]"
            elif table_ids:
                replacements[name] = (
                    next(iter(table_ids)) if len(table_ids) == 1
                    else "[AMBIGUOUS_TABLE_IDENTIFIER]"
                )
            elif column_ids:
                replacements[name] = (
                    next(iter(column_ids)) if len(column_ids) == 1
                    else "[AMBIGUOUS_COLUMN_IDENTIFIER]"
                )
        for schema in schema_names:
            replacements.setdefault(schema.casefold(), "[SCHEMA_IDENTIFIER]")

        result = str(question or "")
        for identifier in sorted(replacements, key=len, reverse=True):
            target = replacements[identifier]
            pattern = re.compile(
                rf"(?<![\w]){re.escape(identifier)}(?![\w])",
                flags=re.IGNORECASE,
            )
            result = pattern.sub(lambda _match, value=target: value, result)
        return result

    @staticmethod
    def _ollama_endpoint_is_loopback(ollama):
        """Only send transient grouped lifecycle labels to a local Ollama endpoint."""
        base_url = str(getattr(ollama, "base_url", "") or "")
        try:
            hostname = (urlparse(base_url).hostname or "").casefold()
        except ValueError:
            return False
        return hostname in {"localhost", "127.0.0.1", "::1"}

    @staticmethod
    def _model_safe_profile_candidates(candidates, allow_value_terms=False):
        """Keep data-derived category tokens local unless Ollama is loopback."""
        result = []
        for table in candidates or []:
            if not isinstance(table, dict):
                continue
            copied = dict(table)
            columns = []
            for column in table.get("columns", []):
                if not isinstance(column, dict):
                    continue
                item = dict(column)
                semantics = item.get("sample_value_semantics")
                if isinstance(semantics, dict):
                    semantics = dict(semantics)
                    if not allow_value_terms:
                        semantics.pop("observed_tokens", None)
                        semantics.pop("observed_token_frequencies", None)
                    item["sample_value_semantics"] = semantics
                columns.append(item)
            copied["columns"] = columns
            result.append(copied)
        return result

    @staticmethod
    def _format_live_data_search_result(search_result):
        """Present only live match evidence; never infer matches from object names."""
        matches = search_result.get("matches") or []
        complete = bool(search_result.get("complete"))
        terms = search_result.get("terms_used") or []
        lines = []
        for index, item in enumerate(matches, start=1):
            columns = ", ".join(
                f"[{column.get('column')}]"
                for column in item.get("matched_columns", [])
            )
            matched_terms = ", ".join(item.get("matched_terms") or [])
            lines.append(
                f"{index}. [{item.get('schema')}].[{item.get('table')}] — "
                f"ستون‌های دارای تطبیق: {columns} — اصطلاحات منطبق: {matched_terms}"
            )

        if matches:
            answer = "تطبیق واقعی در محتوای داده‌های دیتابیس پیدا شد:"
            answer += chr(10) + chr(10).join(lines)
        elif complete:
            answer = (
                "در محتوای ستون‌های متنیِ قابل جست‌وجو، برای اصطلاحات استخراج‌شده "
                "هیچ تطبیقی پیدا نشد."
            )
        else:
            answer = (
                "تا این مرحله تطبیق قطعی پیدا نشد؛ اسکن داده‌ها کامل نشده است و "
                "نمی‌توان نتیجه منفی قطعی اعلام کرد."
            )

        coverage = (
            f"پوشش اسکن: {search_result.get('scanned_table_count', 0)} از "
            f"{search_result.get('eligible_table_count', 0)} جدول دارای ستون متنی؛ "
            f"{search_result.get('failed_table_count', 0)} خطای اسکن."
        )
        answer += chr(10) + coverage
        if not complete:
            answer += chr(10) + "نتیجه ناقص است و نباید به‌عنوان نبود داده تلقی شود."
        return {
            "answer": answer,
            "sql": None,
            "data": {
                "source": "live_sql_server_data_value_search",
                "live_data_search": search_result,
                "search_terms": terms,
                "raw_values_disclosed": False,
            },
            "chart": None,
        }

    @staticmethod
    def _name_blind_discovery_projection(candidates, relationship_graph,
                                         indirect_paths, sampled_relationships):
        """Project database evidence to opaque IDs before it reaches the model.

        Object names, SQL fragments, prior labels and semantic role taxonomies
        are deliberately excluded. Data-derived profiles and relationship
        validation facts remain available.
        """
        projected_tables = []
        column_ids = {}
        for table in candidates or []:
            if not isinstance(table, dict):
                continue
            table_id = str(table.get("table_id") or "")
            if not table_id:
                continue
            projected_columns = []
            for index, column in enumerate(table.get("columns") or [], start=1):
                if not isinstance(column, dict):
                    continue
                column_id = f"{table_id}:C{index:04d}"
                original_name = str(column.get("column") or column.get("column_name") or "")
                if original_name:
                    column_ids[(table_id, original_name.casefold())] = column_id
                projected_columns.append({
                    "column_id": column_id,
                    **{
                        key: column[key] for key in (
                            "data_type", "is_nullable", "is_identity",
                            "sampled_rows", "sample_distinct_count",
                            "sample_distinct_ratio", "sample_null_count",
                            "sample_null_ratio", "sample_min", "sample_max",
                            "sample_value_kinds", "sample_value_semantics",
                            "sample_statistics", "sampled_value_patterns",
                        ) if key in column
                    },
                })
            projected_tables.append({
                "table_id": table_id,
                **{
                    key: table[key] for key in (
                        "column_count", "profiled_column_count", "sampled_rows",
                        "approximate_row_count", "relationship_count",
                        "profiling_error", "column_profile_truncated",
                    ) if key in table
                },
                "columns": projected_columns,
            })

        def opaque_edge(edge):
            if not isinstance(edge, dict):
                return None
            source_id = str(edge.get("from_table_id") or "")
            target_id = str(edge.get("to_table_id") or "")
            if not source_id or not target_id:
                return None
            source_column = (edge.get("from_table") or {}).get("column")
            target_column = (edge.get("to_table") or {}).get("column")
            return {
                "from_table_id": source_id,
                "to_table_id": target_id,
                "from_column_id": column_ids.get((source_id, str(source_column).casefold()))
                    if source_column is not None else None,
                "to_column_id": column_ids.get((target_id, str(target_column).casefold()))
                    if target_column is not None else None,
                **{
                    key: edge[key] for key in (
                        "direction", "evidence_type", "verified", "confidence",
                        "validation_status", "shared_distinct_value_count",
                        "smaller_sample_coverage", "larger_sample_coverage",
                    ) if key in edge
                },
            }

        projected_graph = [
            item for item in (opaque_edge(edge) for edge in relationship_graph or [])
            if item is not None
        ]
        projected_samples = [
            item for item in (opaque_edge(edge) for edge in sampled_relationships or [])
            if item is not None
        ]
        projected_paths = []
        for path in indirect_paths or []:
            if not isinstance(path, dict):
                continue
            projected_paths.append({
                key: path[key] for key in (
                    "table_ids", "hop_count", "evidence_type",
                    "evidence_types", "all_edges_verified",
                ) if key in path
            })
        return {
            "candidates": projected_tables,
            "relationship_graph": projected_graph,
            "indirect_relationship_paths": projected_paths,
            "sampled_value_relationships": projected_samples,
            "identity_mapping": {
                "table_ids": sorted({item["table_id"] for item in projected_tables}),
                "column_ids": sorted(column_ids.values()),
            },
        }

    def _discover_table_role(self, connection, question, snapshot, question_plan=None):
        opaque_catalog = OpaqueCatalog(snapshot)
        corrections = (
            self._semantic_memory_context(snapshot.get("source"))
            if self.knowledge_store and snapshot.get("source") else []
        )
        correction_fingerprint = (
            self.knowledge_store._cache_key(corrections)
            if self.knowledge_store else "none"
        )
        from app.analysis.question_dictionary import question_fingerprint
        cache_key = (
            "semantic_discovery_v9_embedding_retrieval:" + question_fingerprint(question)
            + ":" + correction_fingerprint
        )
        profile = (self.knowledge_store.get_cached_analysis(self.snapshot_id, "table_profile", DataProfiler.VERSION)
                   if self.knowledge_store and self.snapshot_id is not None else None)
        if profile is None:
            return {
                "answer": (
                    "برای تحلیل معنایی و کشف جدول‌های مرتبط، ابتدا اسکن دستی دیتابیس "
                    "و ایجاد پروفایل محلی را اجرا کنید. در پاسخ به سؤال، اسکن کامل "
                    "خودکار انجام نمی‌شود."
                ),
                "sql": None,
                "semantic_dictionary": self._save_unresolved_dictionary(
                    question,
                    {
                        "intent": "database profile required",
                        "operation": "semantic_discovery",
                        "ambiguities": ["The local table profile is missing; a manual scan is required."],
                    },
                ),
                "data": {"validation": "profile_missing", "scan_required": True},
                "chart": None,
            }
        from app.analysis.semantic_map import build_semantic_map
        semantic_map_version = self._semantic_map_cache_version(snapshot, profile)
        semantic_map = (
            self.knowledge_store.get_cached_analysis(
                self.snapshot_id, "semantic_map", semantic_map_version
            )
            if self.knowledge_store and self.snapshot_id is not None else None
        )
        if semantic_map is None:
            semantic_map = build_semantic_map(profile, snapshot, ollama=self.ollama, model=self.model)
            if self.knowledge_store and self.snapshot_id is not None:
                self.knowledge_store.save_cached_analysis(
                    self.snapshot_id, "semantic_map", semantic_map_version, semantic_map
                )
        semantic_map_summary = {
            "version": semantic_map_version,
            "profile_version": semantic_map.get("profile_version"),
            "table_count": semantic_map.get("table_count", 0),
            "business_concept_hypothesis_count": semantic_map.get(
                "business_concept_hypothesis_count", 0
            ),
            "structural_hypothesis_count": semantic_map.get(
                "structural_hypothesis_count", 0
            ),
            "data_shape_hypothesis_count": semantic_map.get(
                "data_shape_hypothesis_count", 0
            ),
            "data_relationship_count": semantic_map.get("data_relationship_count", 0),
            "raw_values_disclosed": False,
        }
        cached_analysis = (self.knowledge_store.get_cached_analysis(self.snapshot_id, "semantic_discovery", cache_key)
                           if self.knowledge_store and self.snapshot_id is not None else None)
        if cached_analysis is not None:
            from app.analysis.table_validator import validate_discovery_candidates
            cached_concepts = cached_analysis.get("business_concept_evidence") or (
                semantic_map.get("business_concept_evidence") or {}
            )
            cached_analysis["business_concept_evidence"] = cached_concepts
            cached_analysis["semantic_map_summary"] = semantic_map_summary
            cached_analysis = validate_discovery_candidates(
                connection, cached_analysis, profile, snapshot, self.timeout
            )
            if not cached_analysis.get("tables") and not cached_analysis.get("discovery_source"):
                from app.analysis.discovery_fallback import build_discovery_fallback
                fallback = build_discovery_fallback(question, cached_concepts)
                if fallback:
                    cached_analysis.update(fallback)
                    cached_analysis = validate_discovery_candidates(
                        connection, cached_analysis, profile, snapshot, self.timeout
                    )
            cached_analysis = self._validate_business_concept_hypotheses(
                connection, cached_analysis, profile, snapshot, self.timeout
            )
            cached_analysis = self._attach_relationship_evidence(cached_analysis, profile, snapshot, connection, self.timeout)
            dictionary_entry = self._save_discovery_dictionary(question, cached_analysis, profile)
            query_evidence = self._build_discovery_query_evidence(
                cached_analysis, profile, snapshot
            )
            return {"answer": self._format_discovery_answer(cached_analysis, profile), "sql": None,
                    "semantic_dictionary": dictionary_entry,
                    "data": {"analysis": cached_analysis, "query_evidence": query_evidence,
                        "profile_summary": {
                        "profiled_table_count": profile["profiled_table_count"],
                        "total_table_count": profile["total_table_count"],
                        "failed_table_count": profile["failed_table_count"],
                        "truncated": profile["truncated"], "raw_values_disclosed": False},
                        "cache": "hit", "live_validation": True}, "chart": None}
        all_tables = profile.get("tables", [])
        if not all_tables:
            dictionary_entry = self._save_unresolved_dictionary(
                question, {"intent": "discover database entities", "operation": "schema_discovery"}
            )
            return {
                "answer": "هیچ جدولی در نمایه دانش ثبت نشده است.",
                "sql": None, "semantic_dictionary": dictionary_entry,
                "data": {"profile": profile}, "chart": None,
            }

        # Catalog identifiers are for local lookup/SQL only. The semantic model
        # receives a question with any matching schema/table/column names redacted.
        discovery_question = self._name_blind_discovery_question(question, profile)

        # Reuse the same evidence-ranked retrieval as ordinary SQL questions.
        candidate_limit = self._discovery_candidate_limit(profile)
        ranked_candidates = self._rank_profile_tables(
            profile, question, limit=candidate_limit
        )
        # Apply the same dense retrieval path used by ordinary SQL planning.
        # This is especially important when the model initially abstains and
        # triggers autonomous schema discovery.
        ranked_candidates = self._augment_profile_candidates_with_embeddings(
            profile, question, ranked_candidates, limit=min(max(candidate_limit, 30), 80)
        )
        # Open-vocabulary expansion searches the full profile, not only the
        # structurally ranked top-N. The model supplies terms, never object IDs.
        expanded_terms = []
        if isinstance(self.ollama, OllamaClient):
            try:
                from app.analysis.open_vocabulary_retrieval import (
                    expand_question_terms, rank_profile_tables_by_terms,
                )
                expanded_terms = expand_question_terms(self.ollama, self.model, discovery_question)
            except (OllamaError, ValueError, TypeError, json.JSONDecodeError):
                expanded_terms = []
        if expanded_terms:
            expanded_candidates = rank_profile_tables_by_terms(
                profile, expanded_terms, limit=min(max(candidate_limit, 30), 80)
            )
            existing_ids = {
                str(item.get("table_id")) for item in ranked_candidates
                if item.get("table_id")
            }
            for candidate in expanded_candidates:
                table_id = str(candidate.get("table_id") or "")
                if table_id and table_id not in existing_ids:
                    ranked_candidates.append(candidate)
                    existing_ids.add(table_id)
            ranked_candidates.sort(
                key=lambda item: (
                    float((item.get("retrieval_evidence") or {}).get("score") or 0),
                    str(item.get("table_id") or ""),
                ),
                reverse=True,
            )
            ranked_candidates = ranked_candidates[:max(candidate_limit, 80)]

        # Value-location questions require live inspection of stored values.
        # Catalog names and structural hypotheses are never accepted as matches.
        if (question_plan or {}).get("search_stored_values", False):
            from app.analysis.live_data_search import search_profiled_data_for_terms
            if not expanded_terms:
                search_result = {
                    "method": "live_parameterized_text_data_search_v1",
                    "status": "no_search_terms",
                    "terms_used": [],
                    "eligible_table_count": 0,
                    "scanned_table_count": 0,
                    "matched_table_count": 0,
                    "failed_table_count": 0,
                    "complete": False,
                    "matches": [],
                    "raw_values_disclosed": False,
                }
            else:
                try:
                    search_result = search_profiled_data_for_terms(
                        connection, profile, expanded_terms,
                        timeout=self.timeout, snapshot=snapshot,
                    )
                except Exception as exc:
                    search_result = {
                        "method": "live_parameterized_text_data_search_v1",
                        "status": "unavailable",
                        "error_type": type(exc).__name__,
                        "terms_used": expanded_terms,
                        "eligible_table_count": 0,
                        "scanned_table_count": 0,
                        "matched_table_count": 0,
                        "failed_table_count": 1,
                        "complete": False,
                        "matches": [],
                        "raw_values_disclosed": False,
                    }
            return self._format_live_data_search_result(search_result)

        dictionary_entries = []
        if self.knowledge_store and self.snapshot_id is not None:
            from app.analysis.question_dictionary import relevant_dictionary_entries
            dictionary_index = self.knowledge_store.get_cached_analysis(
                self.snapshot_id, "question_dictionary", "recent"
            ) or []
            candidate_names = {
                f"{item.get('schema')}.{item.get('table')}".casefold()
                for item in ranked_candidates
            }
            dictionary_entries = relevant_dictionary_entries(
                dictionary_index, candidate_names, limit=12
            )
            profile_by_name = {
                f"{item.get('schema')}.{item.get('table')}".casefold(): item
                for item in profile.get("tables", [])
            }
            for entry in dictionary_entries:
                for table_ref in entry.get("tables", []):
                    identity = str(table_ref).casefold()
                    if identity in candidate_names or identity not in profile_by_name:
                        continue
                    restored = profile_by_name[identity]
                    ranked_candidates.append({
                        **restored,
                        "retrieval_method": "validated_semantic_question_dictionary",
                        "retrieval_evidence": {
                            "source": "prior_question_dictionary",
                            "intent": entry.get("intent", ""),
                        },
                        "columns": restored.get("columns", [])[:40],
                    })
                    candidate_names.add(identity)
                    if len(candidate_names) >= 12:
                        break
                if len(candidate_names) >= 12:
                    break
        if not ranked_candidates:
            dictionary_entry = self._save_unresolved_dictionary(
                question, {"intent": "discover database entities", "operation": "schema_discovery"}
            )
            return {
                "answer": (
                    "در پروفایل موجود شواهد کافی برای انتخاب جدول مرتبط پیدا نشد؛ "
                    "هیچ جدولی به‌صورت تصادفی انتخاب نشد."
                ),
                "sql": None,
                "semantic_dictionary": dictionary_entry,
                "data": {"profiled_table_count": profile.get("profiled_table_count", 0),
                         "candidate_count": 0, "live_validation": False},
                "chart": None,
            }
        selected_tables = ranked_candidates
        data_links = (profile.get("data_relationships") or {}).get("relationships", [])
        candidate_ids = {item["table_id"] for item in selected_tables}
        data_links = [
            link for link in data_links
            if link.get("from_table_id") in candidate_ids
            or link.get("to_table_id") in candidate_ids
        ][:50]
        id_by_identity = {
            (value["schema"].casefold(), value["table"].casefold()): key
            for key, value in profile["table_identity_map"].items()
        }
        from app.analysis.relationship_graph import build_relationship_evidence
        relationship_evidence = build_relationship_evidence(
            snapshot, id_by_identity, candidate_ids, max_hops=4, max_paths=200,
            data_relationships=profile.get("data_relationships"),
            module_analysis=snapshot.get("module_analysis"),
        )
        relationship_graph = relationship_evidence["direct_relationships"]
        all_concept_evidence = semantic_map.get("business_concept_evidence") or {}
        opaque_evidence = self._name_blind_discovery_projection(
            selected_tables,
            relationship_graph,
            relationship_evidence["indirect_paths"],
            data_links,
        )
        compact_candidates = self._model_safe_profile_candidates(
            opaque_evidence["candidates"],
            allow_value_terms=self._ollama_endpoint_is_loopback(self.ollama),
        )

        prompt = {
            "question": discovery_question,
            "analysis_method": profile["method"],
            "semantic_map_summary": semantic_map_summary,
            "search_scope": ("All indexed tables were profiled and ranked; detailed evidence is a bounded set of top structural candidates and their connected neighbors, not an exhaustive per-table payload."),
            "matched_table_count": len(ranked_candidates),
            "profiled_table_count": profile["profiled_table_count"],
            "total_table_count": profile["total_table_count"],
            "candidates": compact_candidates,
            "relationship_graph": opaque_evidence["relationship_graph"],
            "indirect_relationship_paths": opaque_evidence["indirect_relationship_paths"],
            "sampled_value_relationships": opaque_evidence["sampled_value_relationships"],
            "identity_mapping": opaque_evidence["identity_mapping"],
            "business_concept_hypotheses": [],
            "structural_role_hypotheses": [],
            "data_shape_hypotheses": [],
            "relationship_path_limits": {
                "max_hops": relationship_evidence["max_hops"],
                "truncated": relationship_evidence["truncated"],
            },
            "relationship_coverage": (
                (profile.get("data_relationships") or {}).get("relationship_coverage")
                or {"complete": True, "status": "not_reported"}
            ),
            "instructions": (
                "Identify the requested business-data table(s) from database contents and "
                "name-independent evidence. Schema, table and column names are opaque identifiers "
                "only: do not use their words, spelling, or naming conventions as evidence of business "
                "meaning. Use data types, sampled value patterns, distributions, row counts, "
                "cardinality and independently validated relationships. Sampled-value overlaps between columns with "
                "different names are independent probabilistic join evidence; consider them "
                "alongside row shapes, cardinality, dates, measures and graph structure. "
                "Interpret the requested meaning with open-vocabulary semantic reasoning; do not require "
                "the question's words to occur in table or column names and do not use a fixed business-term "
                "dictionary. Return JSON with role, operation, measures, dimensions, formula_components, "
                "evidence_requirements, ambiguities, tables [{table_id,reason,confidence}], and reference columns only by column_id. "
                "Also return validation_plan: {checks:[{column_id,metric,operator,value}]} with up to 12 falsifiable, "
                "domain-neutral statistical constraints derived from the proposed interpretation. Allowed metrics are "
                "nonnull_ratio, distinct_ratio, min, max, mean, stddev; allowed operators are gte, lte, eq, between "
                "(between uses lower and upper). Use only referenced opaque column IDs and numeric thresholds; "
                "do not encode business labels, fixed role names, or assumptions based on object names. "
                "If no meaningful independent statistical test can be stated, return an empty checks array. "
                "These checks will be recomputed by SQL Server and may contradict your hypothesis. "
                "State evidence and uncertainty. Describe measures and formula components as hypotheses unless independently "
                "validated. Explicitly list missing evidence and unresolved alternative interpretations. "
                "Confidence low/medium/high must describe support from supplied database evidence, not model "
                "intuition. If evidence is insufficient return role unknown and empty tables. "
                "Non-FK value overlaps are only probabilistic hints, never proven joins; "
                "do not present them as verified relationships. If relationship_coverage.complete "
                "is false, missing cross-scope links are unknown, not evidence of absence. "
                "Structural-role hypotheses "
                "are unvalidated and must not be presented as confirmed business meaning. "
                "Never infer meaning from object identifiers; return column references only as opaque column_id values."
            ),
        }
        try:
            prompt_json = self._fit_discovery_prompt(prompt, max_chars=16000)
            raw = self._chat_name_blind(opaque_catalog, discovery_question, self.model, [
                {"role": "system", "content": (
                    "You are a database forensic analyst. Treat schema, table and column names "
                    "as opaque identifiers, never as evidence of business meaning. Analyze actual "
                    "profiled data distributions, value patterns, row shapes, SQL types, sampled "
                    "value-overlap evidence, query/module logic and relationships. "
                    "Do not use schema, table, column, SQL module, prior dictionary, or human-label names; all object references are opaque IDs. "
                    "A sampled overlap is probabilistic, not a verified foreign key. "
                    "Infer the requested operation, measures, dimensions and possible formula components "
                    "using open-vocabulary semantics, not a fixed business taxonomy. Keep hypotheses separate "
                    "from verified facts, state evidence requirements and ambiguities, and set confidence only "
                    "from independent catalog, profile, sample and read-only validation evidence. "
                    "Return JSON only."
                )},
                {"role": "user", "content": prompt_json},
            ], response_format="json", max_output_tokens=1024)
            analysis = self._parse_discovery(raw)
            from app.analysis.business_concepts import attach_open_vocabulary_hypotheses
            analysis["business_concept_evidence"] = attach_open_vocabulary_hypotheses(
                analysis, profile, all_concept_evidence
            )
            analysis["semantic_map_summary"] = semantic_map_summary
            if analysis.get("role") == "unknown" or not analysis.get("tables"):
                from app.analysis.discovery_fallback import build_discovery_fallback
                fallback = build_discovery_fallback(question, all_concept_evidence)
                if fallback:
                    analysis.update(fallback)

            from app.analysis.table_validator import validate_discovery_candidates
            analysis = validate_discovery_candidates(
                connection, analysis, profile, snapshot, self.timeout
            )
            if not analysis.get("tables") and not analysis.get("discovery_source"):
                from app.analysis.discovery_fallback import build_discovery_fallback
                fallback = build_discovery_fallback(question, all_concept_evidence)
                if fallback:
                    analysis.update(fallback)
                    analysis = validate_discovery_candidates(
                        connection, analysis, profile, snapshot, self.timeout
                    )
            analysis = self._validate_business_concept_hypotheses(
                connection, analysis, profile, snapshot, self.timeout
            )
            analysis = self._attach_relationship_evidence(analysis, profile, snapshot, connection, self.timeout)
            if self.knowledge_store and self.snapshot_id is not None:
                self.knowledge_store.save_cached_analysis(
                    self.snapshot_id, "semantic_discovery", cache_key, analysis)
            dictionary_entry = self._save_discovery_dictionary(question, analysis, profile)
        except (OllamaError, ValueError) as exc:
            self._save_unresolved_dictionary(
                question,
                {
                    "intent": "discover database meaning",
                    "operation": "semantic_discovery",
                    "ambiguities": ["Discovery could not complete because an analysis dependency failed."],
                },
            )
            raise AssistantError(str(exc)) from exc
        query_evidence = self._build_discovery_query_evidence(
            analysis, profile, snapshot
        )
        return {"answer": self._format_discovery_answer(analysis, profile), "sql": None,
                "semantic_dictionary": dictionary_entry,
                "data": {"analysis": analysis, "query_evidence": query_evidence,
                         "profile_summary": {
                             "profiled_table_count": profile["profiled_table_count"],
                             "total_table_count": profile["total_table_count"],
                             "failed_table_count": profile["failed_table_count"],
                             "truncated": profile["truncated"],
                             "raw_values_disclosed": False, "cache": "miss"},
                         "live_validation": True}, "chart": None}

    @staticmethod
    def _validate_business_concept_hypotheses(connection, analysis, profile, snapshot, timeout=30):
        """Live-check row presence and semantic-column coverage for discovered hypotheses."""
        from collections import defaultdict
        from app.analysis.business_concept_validator import validate_business_concept_candidates

        analysis = analysis if isinstance(analysis, dict) else {}
        evidence = analysis.get("business_concept_evidence") or {}
        hypotheses = evidence.get("hypotheses", [])
        live_table_ids = {
            str(item.get("table_id"))
            for item in analysis.get("tables", [])
            if isinstance(item, dict)
            and item.get("table_id")
            and item.get("validation") == "live_row_count_checked"
        }
        candidates = defaultdict(list)
        for item in hypotheses:
            if not isinstance(item, dict):
                continue
            concept = str(item.get("concept") or "")
            table_id = str(item.get("table_id") or "")
            if concept and table_id in live_table_ids:
                candidates[concept].append({
                    "table_id": table_id,
                    "column_ids": item.get("referenced_column_ids", []),
                    "validation_plan": item.get("validation_plan", {}),
                })

        if not candidates:
            analysis["business_concept_live_validation"] = {
                "method": "business_concept_read_only_aggregate_validation_v1",
                "candidate_count": 0,
                "validated_concept_count": 0,
                "results": [],
                "raw_values_disclosed": False,
            }
            return analysis

        try:
            validation = validate_business_concept_candidates(
                connection, {"concepts": dict(candidates)}, profile, snapshot,
                timeout=timeout, max_candidates=50,
            )
        except Exception as exc:
            analysis["business_concept_live_validation"] = {
                "method": "business_concept_read_only_aggregate_validation_v1",
                "candidate_count": sum(len(items) for items in candidates.values()),
                "validated_concept_count": 0,
                "results": [],
                "status": "validation_unavailable",
                "error_type": type(exc).__name__,
                "raw_values_disclosed": False,
            }
            return analysis
        analysis["business_concept_live_validation"] = validation
        by_identity = {
            (str(item.get("concept") or ""), str(item.get("table_id") or "")): item
            for item in validation.get("results", [])
        }
        for hypothesis in hypotheses:
            if not isinstance(hypothesis, dict):
                continue
            result = by_identity.get((
                str(hypothesis.get("concept") or ""),
                str(hypothesis.get("table_id") or ""),
            ))
            if result:
                hypothesis["live_data_validation"] = {
                    "status": result.get("status"),
                    "row_count": result.get("row_count"),
                    "column_evidence": result.get("column_evidence", []),
                    "hypothesis_test_status": result.get("hypothesis_test_status"),
                    "supporting_evidence": result.get("supporting_evidence", []),
                    "contradicting_evidence": result.get("contradicting_evidence", []),
                    "unresolved_checks": result.get("unresolved_checks", []),
                    "validation_scope": result.get("validation_scope"),
                    "validated_business_meaning": False,
                }
        return analysis

    @staticmethod
    def _attach_relationship_evidence(analysis, profile, snapshot, connection=None, timeout=30):
        from app.services.discovery_evidence import attach_relationship_evidence

        return attach_relationship_evidence(
            analysis, profile, snapshot, connection=connection, timeout=timeout
        )

    @staticmethod
    def _build_discovery_query_evidence(analysis, profile, snapshot):
        """Create a compact, non-sensitive evidence package for a second SQL-planning pass."""
        analysis = analysis if isinstance(analysis, dict) else {}
        profile = profile if isinstance(profile, dict) else {}
        catalog = (snapshot or {}).get("catalog", {})
        live_results = ((snapshot or {}).get("module_live_validation") or {}).get("results", [])
        live_validation = {
            (str(item.get("schema") or "").casefold(),
             str(item.get("name") or "").casefold()): {
                "status": item.get("status"),
                "method": item.get("method"),
                "error_type": item.get("error_type"),
            }
            for item in live_results if isinstance(item, dict)
        }
        identities = profile.get("table_identity_map", {})
        profiles = {
            str(item.get("table_id")): item
            for item in profile.get("tables", [])
            if isinstance(item, dict) and item.get("table_id")
        }
        validated = {
            str(item.get("table_id")): item
            for item in analysis.get("tables", [])
            if isinstance(item, dict)
            and item.get("table_id")
            and item.get("validation") == "live_row_count_checked"
        }
        included_ids = set(validated)
        declared_edges = []
        identity_to_id = {
            (str(value.get("schema") or "").casefold(),
             str(value.get("table") or "").casefold()): str(table_id)
            for table_id, value in identities.items()
            if isinstance(value, dict)
        }
        for fk in catalog.get("foreign_keys", []):
            parent_id = identity_to_id.get((
                str(fk.get("parent_schema") or "").casefold(),
                str(fk.get("parent_table") or "").casefold(),
            ))
            referenced_id = identity_to_id.get((
                str(fk.get("referenced_schema") or "").casefold(),
                str(fk.get("referenced_table") or "").casefold(),
            ))
            if parent_id in included_ids or referenced_id in included_ids:
                if parent_id:
                    included_ids.add(parent_id)
                if referenced_id:
                    included_ids.add(referenced_id)
                declared_edges.append({
                    key: fk.get(key) for key in (
                        "parent_schema", "parent_table", "parent_column",
                        "referenced_schema", "referenced_table",
                        "referenced_column", "foreign_key_name", "constraint_column_id",
                        "is_disabled", "is_not_trusted",
                    ) if fk.get(key) is not None
                })

        tables = []
        for table_id in sorted(included_ids):
            table_profile = profiles.get(table_id)
            identity = identities.get(table_id) or {}
            if not table_profile or not identity.get("schema") or not identity.get("table"):
                continue
            candidate = validated.get(table_id)
            columns = []
            for column in table_profile.get("columns", []):
                if not isinstance(column, dict) or not column.get("column"):
                    continue
                columns.append({
                    key: column.get(key)
                    for key in (
                        "column", "data_type", "is_nullable",
                        "sample_value_kinds",
                        "sample_value_semantics", "sample_distinct_count",
                        "sample_distinct_ratio",
                    ) if column.get(key) is not None
                })
            tables.append({
                "table_id": table_id,
                "schema": identity["schema"],
                "table": identity["table"],
                "validation": (
                    "live_row_count_checked"
                    if candidate else "catalog_declared_fk_neighbor"
                ),
                "row_count": (
                    (candidate.get("evidence") or {}).get("row_count")
                    if candidate else None
                ),
                "columns": columns,
            })

        relationships = []
        relationship_evidence = analysis.get("relationship_evidence") or {}
        for edge in relationship_evidence.get("direct_relationships", []):
            if not isinstance(edge, dict):
                continue
            if (
                str(edge.get("from_table_id")) in included_ids
                and str(edge.get("to_table_id")) in included_ids
            ):
                relationships.append({
                    key: edge.get(key)
                    for key in (
                        "from_table_id", "to_table_id", "evidence_type",
                        "verified", "confidence", "validation_status",
                        "foreign_key", "from_table", "to_table",
                    ) if edge.get(key) is not None
                })
        sampled_hypotheses = []
        for edge in (profile.get("data_relationships") or {}).get("relationships", []):
            if not isinstance(edge, dict):
                continue
            if (
                str(edge.get("from_table_id")) in included_ids
                and str(edge.get("to_table_id")) in included_ids
            ):
                sampled_hypotheses.append({
                    key: edge.get(key)
                    for key in (
                        "from_table_id", "to_table_id", "from_table", "to_table",
                        "confidence", "validation_status", "verified",
                        "shared_distinct_value_count", "smaller_sample_coverage",
                        "larger_sample_coverage", "validation", "validation_ambiguity",
                    ) if edge.get(key) is not None
                })

        # Static SQL module analysis can expose business formulas and joins that
        # are not represented by table metadata alone. Include only modules whose
        # parsed references intersect the already selected candidate tables.
        module_logic_evidence = []
        module_analysis = (snapshot or {}).get("module_analysis") or {}
        selected_identities = {
            (str(identities.get(table_id, {}).get("schema") or "").casefold(),
             str(identities.get(table_id, {}).get("table") or "").casefold())
            for table_id in included_ids
        }
        selected_schemas_by_name = {}
        for selected_schema, selected_name in selected_identities:
            selected_schemas_by_name.setdefault(selected_name, set()).add(selected_schema)
        for module in module_analysis.get("modules", []):
            if not isinstance(module, dict) or module.get("parse_status") != "parsed":
                continue
            referenced = set()
            for item in module.get("tables", []):
                if not isinstance(item, dict):
                    continue
                referenced_schema = str(item.get("schema") or "").casefold()
                referenced_name = str(item.get("name") or "").casefold()
                # Unqualified SQL references can be matched only when the
                # selected candidates contain that object name in one schema.
                if not referenced_schema:
                    matching_schemas = selected_schemas_by_name.get(referenced_name, set())
                    if len(matching_schemas) == 1:
                        referenced_schema = next(iter(matching_schemas))
                referenced.add((referenced_schema, referenced_name))
            dependencies = module.get("catalog_dependencies") or []
            dependency_refs = {
                (str(item.get("schema") or "").casefold(),
                 str(item.get("object") or "").casefold())
                for item in dependencies if isinstance(item, dict)
                and not item.get("database") and not item.get("server")
            }
            if not (referenced & selected_identities or dependency_refs & selected_identities):
                continue
            module_logic_evidence.append({
                key: module.get(key) for key in (
                    "schema", "name", "type_desc", "definition_status",
                    "parse_status", "statement_count", "select_count",
                    "join_count", "tables", "columns", "functions",
                ) if module.get(key) is not None
            } | {
                "projections": (module.get("projections") or [])[:40],
                "catalog_dependencies": dependencies[:40],
                "live_validation": live_validation.get(
                    (str(module.get("schema") or "").casefold(),
                     str(module.get("name") or "").casefold()),
                    {"status": "not_checked"},
                ),
                "evidence_status": "live_binding_check_is_not_business_semantic_validation",
            })
            if len(module_logic_evidence) >= 20:
                break

        return {
            "role_hypothesis": analysis.get("role"),
            "operation_hypothesis": analysis.get("operation"),
            "measures_hypothesis": analysis.get("measures", []),
            "dimensions_hypothesis": analysis.get("dimensions", []),
            "formula_components_hypothesis": analysis.get("formula_components", []),
            "ambiguities": analysis.get("ambiguities", []),
            "tables": tables,
            "declared_foreign_keys": declared_edges,
            "relationship_evidence": relationships,
            "sampled_relationship_hypotheses": sampled_hypotheses,
            "module_logic_evidence": module_logic_evidence,
            "module_logic_evidence_count": len(module_logic_evidence),
            "business_concept_live_validation": {
                "method": (
                    analysis.get("business_concept_live_validation") or {}
                ).get("method"),
                "results": [
                    {
                        key: item.get(key)
                        for key in (
                            "concept", "table_id", "schema", "table", "status",
                            "row_count", "column_evidence", "hypothesis_test_status",
                            "supporting_evidence", "contradicting_evidence",
                            "unresolved_checks", "validation_plan_check_count",
                            "validation_scope", "validated", "reason",
                        )
                        if item.get(key) is not None
                    }
                    for item in (
                        (analysis.get("business_concept_live_validation") or {}).get(
                            "results", []
                        )
                    )
                    if isinstance(item, dict)
                    and str(item.get("table_id") or "") in included_ids
                ][:50],
                "business_meaning_validated": False,
                "raw_values_disclosed": False,
            },
            "module_logic_limitations": (
                module_analysis.get("limitations", [])
                if module_logic_evidence else []
            ),
            "business_meaning_validated": False,
            "raw_values_disclosed": False,
        }

    @staticmethod
    def _fit_discovery_prompt(prompt, max_chars=90000):
        # Compact every evidence family deterministically while preserving table
        # identity and valid JSON. Relationship hints were previously omitted
        # from the reduction loop and could alone exceed the entire budget.
        compact = json.loads(json.dumps(prompt, ensure_ascii=False, default=str))

        # Local ID-to-catalog mappings are required only when rebuilding SQL
        # after the model responds. They are not model evidence and can contain
        # one entry per database object, overwhelming the bounded prompt (and
        # needlessly exposing catalog identifiers to the model boundary).
        compact.pop("identity_mapping", None)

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

            # First reduce column payloads while preserving opaque IDs and data evidence.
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
                ("prior_semantic_question_dictionary", 0),
                ("business_concept_hypotheses", 0),
                ("structural_role_hypotheses", 0),
                ("data_shape_hypotheses", 0),
                ("sampled_value_relationships", 0),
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
                         ("column_id", "data_type", "is_nullable", "is_identity",
                          "sample_value_kinds",
                          "sample_value_semantics", "sample_distinct_count",
                          "sample_distinct_ratio")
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
            compact.pop("sampled_value_relationships", None)
            compact.pop("business_concept_hypotheses", None)
            compact.pop("structural_role_hypotheses", None)
            compact.pop("data_shape_hypotheses", None)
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
        from app.services.discovery_presenter import format_discovery_answer

        return format_discovery_answer(analysis, profile)

    @staticmethod
    def _validate_query_parameters(sql, parameters):
        if not isinstance(parameters, list) or len(parameters) > 100:
            raise AssistantError("فهرست پارامترهای SQL نامعتبر یا بیش از حد مجاز است.")
        try:
            tree = sqlglot.parse_one(sql, read="tsql")
            placeholder_count = sum(
                isinstance(node, exp.Placeholder) for node in tree.walk()
            )
        except (sqlglot.errors.ParseError, ValueError) as exc:
            raise AssistantError("پارامترهای پرس‌وجو قابل اعتبارسنجی نیستند.") from exc
        if placeholder_count != len(parameters):
            raise AssistantError(
                "تعداد پارامترهای ارسالی با جای‌نگهدارهای SQL برابر نیست؛ "
                "برای جلوگیری از اجرای گزارش ناقص، پرس‌وجو اجرا نشد."
            )
        for value in parameters:
            if value is not None and type(value) not in {str, int, float, bool}:
                raise AssistantError("نوع یکی از پارامترهای SQL مجاز نیست.")
            if isinstance(value, str) and len(value) > 2048:
                raise AssistantError("طول یکی از پارامترهای SQL بیش از حد مجاز است.")
        return parameters

    @staticmethod
    def _validate_report_semantics(question_plan, semantic_dictionary, sql):
        """Validate aggregate SQL against the model's structured operation, not question words."""
        planned_operation = str(
            (question_plan or {}).get("semantic_operation") or "unknown"
        ).casefold()
        dictionary_operation = str(
            (semantic_dictionary or {}).get("operation") or "unknown"
        ).casefold()
        known_operations = {
            "unknown", "lookup", "list", "count", "sum", "average", "minimum",
            "maximum", "grouped_count", "grouped_sum", "grouped_average",
            "distribution", "trend", "comparison", "existence", "scalar",
        }
        if (
            planned_operation in known_operations - {"unknown"}
            and dictionary_operation in known_operations - {"unknown"}
            and planned_operation != dictionary_operation
        ):
            raise AssistantError(
                "عملیات معنایی SQL با برنامه تحلیل سؤال مطابقت ندارد؛ اجرا متوقف شد."
            )
        operation = (
            planned_operation if planned_operation in known_operations - {"unknown"}
            else dictionary_operation
        )
        required_aggregates = {
            "count": "COUNT",
            "grouped_count": "COUNT",
            "sum": "SUM",
            "grouped_sum": "SUM",
            "average": "AVG",
            "grouped_average": "AVG",
            "minimum": "MIN",
            "maximum": "MAX",
        }
        required = set((question_plan or {}).get("required_aggregates") or [])
        if not required and operation in required_aggregates:
            required.add(required_aggregates[operation])
        grouping_required = operation in {
            "grouped_count", "grouped_sum", "grouped_average",
            "distribution", "trend",
        }
        if not required and not grouping_required:
            return
        try:
            tree = sqlglot.parse_one(sql, read="tsql")
        except sqlglot.errors.ParseError as exc:
            raise AssistantError("ساختار گزارش تجمیعی قابل بررسی نیست؛ پرس‌وجو اجرا نشد.") from exc
        aggregate_functions = {
            str(node.sql_name()).upper()
            for node in tree.walk() if isinstance(node, exp.AggFunc)
        }
        if "COUNT_BIG" in aggregate_functions:
            aggregate_functions.add("COUNT")
        missing = sorted(required - aggregate_functions)
        if missing:
            raise AssistantError(
                "بر اساس برنامه معنایی، SQL باید توابع "
                + "، ".join(missing) + " را اجرا کند."
            )
        if grouping_required and tree.args.get("group") is None:
            raise AssistantError(
                "برنامه معنایی گزارش گروه‌بندی‌شده است؛ SQL باید GROUP BY داشته باشد."
            )

    @staticmethod
    def _validated_chart(chart, result):
        if not isinstance(chart, dict) or result.get("truncated"):
            return None
        chart_type = chart.get("type")
        x_key, y_key = chart.get("x_key"), chart.get("y_key")
        columns = result.get("columns", [])
        if (
            chart_type not in {"bar", "line", "pie", "doughnut", "area", "scatter"}
            or x_key not in columns or y_key not in columns or x_key == y_key
        ):
            return None
        rows = result.get("rows", [])
        if not rows:
            return None
        x_values = [row.get(x_key) for row in rows]
        y_values = [row.get(y_key) for row in rows]
        numeric_y = all(
            isinstance(value, (Number, Decimal)) and not isinstance(value, bool)
            for value in y_values
        )
        if not numeric_y:
            return None
        numeric_x = all(
            isinstance(value, (Number, Decimal)) and not isinstance(value, bool)
            for value in x_values
        )
        date_x = all(DatabaseAssistant._is_date_value(value) for value in x_values)
        category_x = all(isinstance(value, str) and value.strip() for value in x_values)
        distinct_x = len({str(value) for value in x_values})
        if chart_type in {"line", "area"} and not date_x:
            return None
        if chart_type in {"bar", "pie", "doughnut"} and (
            not category_x or distinct_x < 2 or distinct_x > 12
        ):
            return None
        if chart_type in {"pie", "doughnut"} and (
            any(value < 0 for value in y_values) or sum(y_values) <= 0
        ):
            return None
        if chart_type == "scatter" and (not numeric_x or len(rows) < 2):
            return None
        return {"type": chart_type, "title": str(chart.get("title") or "گزارش نموداری")[:160],
                "x_key": x_key, "y_key": y_key}

    @staticmethod
    def _is_date_value(value):
        if isinstance(value, (date, datetime)):
            return True
        if not isinstance(value, str) or not value.strip():
            return False
        try:
            datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return True
        except ValueError:
            try:
                date.fromisoformat(value.strip()[:10])
                return True
            except ValueError:
                return False

    @staticmethod
    def _parse_json_object(raw):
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
        if not isinstance(value, dict):
            raise AssistantError("Model response has an invalid structure")
        return value

    @staticmethod
    def _parse(raw):
        value = DatabaseAssistant._parse_json_object(raw)
        # Keep only the SQL planner contract; question-planner output uses the
        # generic JSON parser so its action fields are not discarded.
        allowed_keys = {
            "sql", "explanation", "chart", "parameters", "semantic_dictionary",
            "business_rule_ids",
        }
        payload = {key: item for key, item in value.items() if key in allowed_keys}
        if not payload:
            raise AssistantError("Model response has an invalid structure")
        return payload
