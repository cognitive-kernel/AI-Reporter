"""Question planning orchestration over scanned catalog and semantic evidence."""
import json

from app.llm import LLMProviderError
from app.services.errors import AssistantError
from app.services.question_planner import (
    CATALOG_COLLECTIONS, QuestionPlanError,
    build_question_plan_messages, parse_question_plan,
)


class QuestionPlanningEngine:
    def _plan_question(self, question, schema_context, snapshot, profile,
                       profile_candidates, opaque_catalog):
        catalog = (snapshot or {}).get("catalog") or {}
        semantic_map_context = {}
        if profile and self.knowledge_store and self.snapshot_id is not None:
            try:
                from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
                semantic_map_version = f"{SEMANTIC_MAP_VERSION}:{profile.get('method')}"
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

        from app.analysis.database_inventory import build_database_inventory

        context = {
            "database_inventory": build_database_inventory(snapshot, profile),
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
        observe_retrieval(len(profile_candidates or []))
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


