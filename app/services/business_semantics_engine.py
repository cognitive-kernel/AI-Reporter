"""Business semantics memory and approved rule/formula context services."""
import json

from app.knowledge import SchemaRetriever
from app.analysis.business_rule_compiler import BusinessRuleCompileError
from app.services.errors import AssistantError


class BusinessSemanticsEngine:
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
        except (LLMProviderError, ValueError, TypeError):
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


