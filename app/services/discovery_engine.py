"""Core semantic discovery workflow for opaque database catalogs."""
# ruff: noqa: F401
import json
import re
import time
from datetime import date, datetime
from decimal import Decimal
from numbers import Number
from urllib.parse import urlparse

import sqlglot
from sqlglot import exp

from app.knowledge import SchemaRetriever
from app.analysis.data_profiler import DataProfiler
from app.analysis.opaque_catalog import OpaqueCatalog, OpaqueCatalogError
from app.llm import LLMProviderError
from app.services.errors import AssistantError
from app.services.discovery_support import DiscoverySupport
from app.services.discovery_evidence_engine import DiscoveryEvidenceEngine


class DiscoveryEngine(DiscoverySupport, DiscoveryEvidenceEngine):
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
                profile, snapshot, ollama=self.ollama, model=self.model,
                defer_inference=True,
            )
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
        all_tables = profile.get("tables", []) + profile.get("view_profiles", [])
        if not all_tables:
            dictionary_entry = self._save_unresolved_dictionary(
                question, {"intent": "discover database entities", "operation": "schema_discovery"}
            )
            return {
                "answer": "هیچ جدول یا Viewی در نمایه دانش ثبت نشده است.",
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
        try:
            from app.analysis.open_vocabulary_retrieval import (
                expand_question_terms, rank_profile_tables_by_terms,
            )
            expanded_terms = expand_question_terms(self.ollama, self.model, discovery_question)
        except (LLMProviderError, ValueError, TypeError, json.JSONDecodeError):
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
                for item in (profile.get("tables", []) + profile.get("view_profiles", []))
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
                    "در پروفایل موجود شواهد کافی برای انتخاب جدول یا View مرتبط پیدا نشد؛ "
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
        identity_map = {
            **(profile.get("table_identity_map") or {}),
            **(profile.get("view_identity_map") or {}),
        }
        id_by_identity = {
            (value["schema"].casefold(), value["table"].casefold()): key
            for key, value in identity_map.items()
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
        except (LLMProviderError, ValueError) as exc:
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

