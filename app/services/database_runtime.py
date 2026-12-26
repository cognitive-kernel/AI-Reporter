"""Database runtime handlers with late-bound dependencies for isolated HTTP composition."""
import json
from types import ModuleType
from typing import Any, Callable

from app.services.errors import AssistantError, DomainError

from app.contracts.requests import (
    AskRequest, BusinessFormulaRequest, BusinessRuleApprovalRequest,
    BusinessRuleCandidateRequest, BusinessRuleValidationRequest,
    ConceptInferenceRequest, ConnectionRequest, MultiSourceReportRequest,
    SemanticCorrectionRequest, SourceAskRequest,
)
from app.credentials import CredentialStoreError
from app.sqlserver import SqlServerCredentials, SqlServerError


class _ModuleProxy:
    """Resolve dependencies at call time so tests and runtime swaps remain explicit."""

    def __init__(self, module: ModuleType, name: str):
        self._module = module
        self._name = name

    def __getattr__(self, name: str) -> Any:
        return getattr(getattr(self._module, self._name), name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return getattr(self._module, self._name)(*args, **kwargs)


def build_database_handlers(
    module: ModuleType,
) -> tuple[dict[str, Callable[..., Any]], dict[str, Callable[..., Any]]]:
    settings = _ModuleProxy(module, "settings")
    app = _ModuleProxy(module, "app")
    store = _ModuleProxy(module, "store")
    scan_jobs = _ModuleProxy(module, "scan_jobs")
    preferences = _ModuleProxy(module, "preferences")
    sources = _ModuleProxy(module, "sources")
    source_credentials = _ModuleProxy(module, "source_credentials")
    default_credentials = _ModuleProxy(module, "default_credentials")
    ollama = _ModuleProxy(module, "ollama")
    connect = _ModuleProxy(module, "connect")
    inspect_database = _ModuleProxy(module, "inspect_database")
    DataProfiler = _ModuleProxy(module, "DataProfiler")
    deep_profile_table_key = _ModuleProxy(module, "deep_profile_table_key")
    validate_database_constraints = _ModuleProxy(module, "validate_database_constraints")
    aggregate_confirmed_source_results = _ModuleProxy(module, "aggregate_confirmed_source_results")
    describe_aggregate_output_candidates = _ModuleProxy(module, "describe_aggregate_output_candidates")
    reconcile_source_semantics = _ModuleProxy(module, "reconcile_source_semantics")
    detect_hardware = _ModuleProxy(module, "detect_hardware")
    recommend_model = _ModuleProxy(module, "recommend_model")
    DatabaseAssistant = _ModuleProxy(module, "DatabaseAssistant")
    build_ollama_provider = _ModuleProxy(module, "build_ollama_provider")
    logger = _ModuleProxy(module, "logger")
    _catalog_fingerprint = _ModuleProxy(module, "_catalog_fingerprint")
    _database_identity = _ModuleProxy(module, "_database_identity")
    _deep_profile_queue_complete = _ModuleProxy(module, "_deep_profile_queue_complete")
    _has_complete_change_tracking = _ModuleProxy(module, "_has_complete_change_tracking")
    _public_business_concept_evidence = _ModuleProxy(module, "_public_business_concept_evidence")
    _semantic_map_version_current = _ModuleProxy(module, "_semantic_map_version_current")
    _validate_business_rule_definition = _ModuleProxy(module, "_validate_business_rule_definition")

    def _deep_profile_checkpoint_handlers(
        snapshot, table_keys=None, checkpoint_namespace="deep_profile_table",
        queue_namespace="deep_profile_queue",
    ):
        source = snapshot.get("source") or {}
        catalog_fingerprint = _catalog_fingerprint(snapshot) if table_keys is None else ""
        queue_initialized = False
        candidate_table_keys = []
    
        def load(unit_key, fingerprint):
            return store.get_analysis_checkpoint(
                source, checkpoint_namespace, unit_key, fingerprint
            )
    
        def save(unit_key, fingerprint, payload):
            store.save_analysis_checkpoint(
                source, checkpoint_namespace, unit_key, fingerprint, payload
            )
    
        def publish_queue(payload):
            nonlocal queue_initialized, candidate_table_keys
            # A partial incremental pass must never prune checkpoints for untouched tables.
            if table_keys is None:
                if "candidate_table_keys" in payload:
                    candidate_table_keys = list(payload["candidate_table_keys"])
                    if not queue_initialized:
                        store.prune_analysis_checkpoints(
                            source, checkpoint_namespace, candidate_table_keys
                        )
                        queue_initialized = True
                persisted = {
                    key: value for key, value in payload.items()
                    if key not in {
                        "candidate_table_keys", "completed_table_keys", "pending_table_keys"
                    }
                }
                queue_status = (
                    "in_progress" if int(payload.get("pending_table_count") or 0) else "completed"
                )
                store.save_analysis_checkpoint(
                    source, queue_namespace, "queue", catalog_fingerprint, persisted,
                    status=queue_status,
                )
    
        return load, save, publish_queue if table_keys is None else None
    
    
    def _table_profile_checkpoint_handlers(snapshot, checkpoint_namespace):
        source = snapshot.get("source") or {}

        def load(unit_key, fingerprint):
            return store.get_analysis_checkpoint(
                source, checkpoint_namespace, unit_key, fingerprint
            )

        def save(unit_key, fingerprint, payload):
            store.save_analysis_checkpoint(
                source, checkpoint_namespace, unit_key, fingerprint, payload
            )

        return load, save


    def _profile_database(connection, snapshot, table_keys=None):
        profiler = DataProfiler(
            sample_rows=settings.scan_profile_sample_rows,
            query_timeout_seconds=settings.sql_query_timeout_seconds,
            max_elapsed_seconds=settings.scan_profile_max_seconds,
            deep_sample_rows=settings.scan_deep_profile_sample_rows,
            deep_profile_max_elapsed_seconds=settings.scan_deep_profile_max_seconds,
        )
        kwargs = {"progress_callback": _scan_progress}
        if table_keys is not None:
            kwargs["table_keys"] = table_keys
        load, save, queue = _deep_profile_checkpoint_handlers(snapshot, table_keys)
        table_load, table_save = _table_profile_checkpoint_handlers(
            snapshot, "table_profile"
        )
        kwargs.update({
            "checkpoint_load": load,
            "checkpoint_save": save,
            "queue_callback": queue,
            "fingerprint_context": {"profiler_version": DataProfiler.VERSION},
            "table_checkpoint_load": table_load,
            "table_checkpoint_save": table_save,
        })
        return profiler.profile(connection, snapshot, **kwargs)
    
    
    def _invalidate_concept_inference_batches(source, previous_profile, merged_profile, plan):
        """Invalidate only stable inference batches touched by changed/new/deleted tables."""
        from app.analysis.autonomous_concept_discovery import concept_inference_checkpoint_keys
    
        def identity(schema, table):
            return str(schema or "").casefold(), str(table or "").casefold()
    
        previous_ids = {
            identity(item.get("schema"), item.get("table")): str(item.get("table_id") or "")
            for item in (previous_profile or {}).get("tables", [])
            if isinstance(item, dict)
        }
        current_ids = {
            identity(item.get("schema"), item.get("table")): str(item.get("table_id") or "")
            for item in (merged_profile or {}).get("tables", [])
            if isinstance(item, dict)
        }
        changed_keys = {
            identity(schema, table)
            for schema, table in (
                (plan.get("new_table_keys") or []) + (plan.get("changed_table_keys") or [])
            )
        }
        deleted_keys = {
            identity(schema, table) for schema, table in (plan.get("deleted_table_keys") or [])
        }
        affected = set()
        for key in changed_keys:
            table_id = current_ids.get(key)
            if table_id:
                affected.update(concept_inference_checkpoint_keys(table_id))
        for key in deleted_keys:
            table_id = previous_ids.get(key)
            if table_id:
                affected.update(concept_inference_checkpoint_keys(table_id))
        if affected:
            store.clear_analysis_checkpoint_units(
                source, "concept_inference_batch", sorted(affected)
            )
    
    
    def _profile_database_incrementally(
        connection, snapshot, source, force_rebuild=False, resume=False,
        resume_concepts=False,
    ):
        """Reuse unchanged table profiles only when SQL Server Change Tracking proves safety."""
        from app.analysis.incremental_profile import (
            IncrementalProfileMergeError, merge_incremental_profiles,
        )
        from app.sqlserver.incremental_sync import (
            tracking_state, tracking_tables, build_incremental_plan,
            detect_changed_table_ids,
        )
    
        def full_profile(reason):
            # A first attempt invalidates stale work; resumed attempts keep durable
            # per-table and per-inference-batch checkpoints from the interrupted run.
            if not resume:
                store.clear_analysis_checkpoints(source, "deep_profile_table")
                store.clear_analysis_checkpoints(source, "table_profile")
            if not resume_concepts:
                store.clear_analysis_checkpoints(source, "concept_inference_batch")
            _scan_progress({
                "table_profile_initialized": True,
                "concept_inference_initialized": True,
                "stage": "incremental_sync",
                "status": "running",
                "message": f"اسکن کامل پروفایل به‌دلیل {reason} اجرا می‌شود",
                "incremental_mode": "full",
                "incremental_reason": reason,
            })
            return _profile_database(connection, snapshot), {
                "mode": "full", "reason": reason,
            }
    
        if force_rebuild:
            return full_profile("forced_rebuild")
    
        active_index = store.get_database_index(source)
        previous_state = store.get_incremental_sync_state(source)
        if not active_index or not previous_state:
            return full_profile("incremental_checkpoint_or_index_missing")
    
        previous_record = store.get_snapshot_record(active_index.get("snapshot_id"))
        if not previous_record:
            return full_profile("previous_snapshot_missing")
    
        tracking = tracking_state(snapshot)
        tracked_tables = tracking_tables(snapshot)
        if tracking is None or tracked_tables is None:
            return full_profile("change_tracking_unavailable_or_incomplete")
    
        try:
            changed_ids = detect_changed_table_ids(
                connection,
                tracked_tables,
                previous_state.get("current_version"),
                batch_size=100,
                timeout=min(settings.sql_query_timeout_seconds, 10),
            )
            plan = build_incremental_plan(
                snapshot,
                previous_record.get("snapshot"),
                previous_state,
                active_index.get("profile"),
                changed_ids,
            )
        except Exception as exc:
            logger.warning("Incremental planning failed; falling back to full profile: %s",
                           type(exc).__name__)
            return full_profile("incremental_planning_failed")
    
        if plan.get("mode") != "incremental":
            return full_profile(str(plan.get("reason") or "incremental_plan_rejected"))
    
        selected_keys = plan.get("profile_table_keys") or []
        if selected_keys and not resume:
            changed_unit_keys = [deep_profile_table_key(schema, table) for schema, table in selected_keys]
            store.clear_analysis_checkpoint_units(
                source, "deep_profile_table", changed_unit_keys
            )
            store.clear_analysis_checkpoint_units(
                source, "table_profile", [
                    json.dumps([schema.casefold(), table.casefold()], ensure_ascii=False,
                               separators=(",", ":"))
                    for schema, table in selected_keys
                ]
            )
        if not resume:
            _scan_progress({"table_profile_initialized": True})
        if selected_keys:
            partial = _profile_database(connection, snapshot, table_keys=selected_keys)
            if (
                partial.get("table_truncated")
                or partial.get("budget_exhausted")
                or partial.get("failed_table_count")
            ):
                return full_profile("partial_profile_incomplete")
        else:
            partial = {
                "method": DataProfiler.VERSION,
                "tables": [],
                "failures": [],
                "failed_table_count": 0,
                "truncated": False,
                "truncation_reasons": [],
                "data_relationships": {"relationships": [], "raw_values_disclosed": False},
                "raw_values_disclosed": False,
            }
    
        try:
            merged = merge_incremental_profiles(
                active_index.get("profile"), partial, plan, snapshot,
            )
        except IncrementalProfileMergeError as exc:
            logger.warning("Incremental profile merge rejected; falling back to full profile: %s",
                           str(exc))
            return full_profile("incremental_profile_merge_rejected")
    
        if not resume_concepts:
            _invalidate_concept_inference_batches(
                source, active_index.get("profile") or {}, merged, plan
            )
            _scan_progress({"concept_inference_initialized": True})
    
        if hasattr(DataProfiler, "resume_deep_profiles"):
            profiler = DataProfiler()
            load, save, queue = _deep_profile_checkpoint_handlers(snapshot)
            profiler.resume_deep_profiles(
                connection, merged,
                checkpoint_load=load,
                checkpoint_save=save,
                queue_callback=queue,
                fingerprint_context={"profiler_version": DataProfiler.VERSION},
                progress_callback=_scan_progress,
            )
    
        _scan_progress({
            "stage": "incremental_sync",
            "status": "completed",
            "message": (
                f"پروفایل افزایشی تکمیل شد؛ {len(plan.get('new_table_keys', []))} جدول جدید، "
                f"{len(plan.get('changed_table_keys', []))} جدول تغییرکرده و "
                f"{len(plan.get('deleted_table_keys', []))} جدول حذف‌شده"
            ),
            "incremental_mode": "incremental",
            "incremental_plan": plan,
        })
        return merged, plan
    
    
    def _save_incremental_sync_checkpoint(source, snapshot):
        """Advance the Change Tracking watermark only after the local index is published."""
        from app.sqlserver.incremental_sync import tracking_state, tracking_tables
    
        tracking = tracking_state(snapshot)
        tables = tracking_tables(snapshot)
        if tracking is None or tables is None:
            return False
        try:
            if len(tables) != int(tracking.get("user_table_count")):
                return False
            store.save_incremental_sync_state(
                source,
                int(tracking["current_version"]),
                _catalog_fingerprint(snapshot),
                list(tables.values()),
            )
            return True
        except Exception:
            logger.exception("Could not publish incremental Change Tracking checkpoint")
            return False
    
    
    def _scan_progress(event):
        scan_jobs.publish(event)
    
    
    
    
    
    def _replace_ollama(base_url, timeout_seconds):
        module.ollama = build_ollama_provider(
            base_url, settings.ollama_fallback_base_url, timeout_seconds,
            settings.ollama_num_ctx, settings.llm_retry_attempts,
        )
        app.state.ollama = module.ollama
        app.state.llm_providers.register("ollama", module.ollama)
    
    
    app.state.update_ollama = _replace_ollama
    
    
    def _saved():
        return preferences.load()
    
    
    def _password(explicit=None):
        if explicit:
            return explicit
        return default_credentials.get("SQLServer")
    
    
    def _credentials(request):
        saved = _saved()
        try:
            password = _password(request.password)
        except CredentialStoreError as exc:
            raise DomainError(status_code=503, detail="مخزن امن اعتبارنامه در دسترس نیست.") from exc
        if not password:
            raise DomainError(status_code=400, detail="رمز عبور وارد یا در تنظیمات ذخیره نشده است.")
        return SqlServerCredentials(host=request.host, port=request.port,
            database=request.database, username=request.username, password=password,
            driver=request.driver, encrypt=saved.get("encrypt", settings.sql_encrypt),
            trust_server_certificate=saved.get("trust_server_certificate",
                settings.sql_trust_server_certificate))
    
    
    
    
    
    
    def _build_semantic_map_with_inference(
        connection, profile, snapshot, progress_callback=None, max_batches=None,
        defer_inference=False,
    ):
        """Build the local evidence map; optionally defer LLM inference to question time."""
        if defer_inference:
            from app.analysis.semantic_map import build_semantic_map
            semantic_map = build_semantic_map(
                profile, snapshot, defer_inference=True,
            )
            concept_evidence = semantic_map.get("business_concept_evidence") or {}
            validation = {
                "method": "question_conditioned_concept_validation_v1",
                "candidate_count": 0,
                "results": [],
                "validated_concept_count": 0,
                "status": "deferred",
                "reason": "question_conditioned_inference",
            }
            concept_evidence["validation_status"] = "deferred"
            concept_evidence["independent_validation"] = validation
            if progress_callback:
                progress_callback({
                    "stage": "concept_inference",
                    "event_type": "inference_deferred",
                    "message": (
                        "پروفایل ساختاری و آماری همه جدول‌ها ذخیره شد؛ "
                        "استنتاج زبانی فقط هنگام پرسش و روی شواهد مرتبط اجرا می‌شود."
                    ),
                    "total_tables": len(profile.get("tables", [])),
                    "total_batches": 0,
                    "completed_tables": 0,
                    "completed_batches": 0,
                    "hypothesis_count": 0,
                    "status": "completed",
                })
            return semantic_map, validation

        saved_settings = _saved()
        if saved_settings.get("ollama_base_url"):
            module.ollama = build_ollama_provider(
                saved_settings["ollama_base_url"],
                settings.ollama_fallback_base_url,
                saved_settings.get("ollama_timeout_seconds", settings.ollama_timeout_seconds),
                settings.ollama_num_ctx,
                settings.llm_retry_attempts,
            )
            app.state.ollama = module.ollama
            app.state.llm_providers.register("ollama", module.ollama)
            ollama = module.ollama
        ollama_status = ollama.health()
        installed_models = {
            item.get("name") for item in ollama_status.get("models", [])
            if isinstance(item, dict) and item.get("name")
        }
        scan_model = saved_settings.get("model")
        if not ollama_status.get("available"):
            scan_model = None
        elif scan_model not in installed_models:
            hardware = detect_hardware()
            scan_model = recommend_model(
                ollama_status.get("models", []),
                hardware.get("ram_available_gb"),
                hardware.get("gpu"),
            )
    
        from app.analysis.semantic_map import build_semantic_map
        source_identity = snapshot.get("source") or {}
        def load_checkpoint(unit_key, fingerprint):
            return store.get_analysis_checkpoint(
                source_identity, "concept_inference_batch", unit_key, fingerprint
            )
        def save_checkpoint(unit_key, fingerprint, payload):
            store.save_analysis_checkpoint(
                source_identity, "concept_inference_batch", unit_key, fingerprint, payload
            )
        semantic_map = build_semantic_map(
            profile, snapshot,
            ollama=ollama if ollama_status.get("available") else None,
            model=scan_model,
            progress_callback=progress_callback,
            checkpoint_load=load_checkpoint,
            checkpoint_save=save_checkpoint,
            max_batches=max_batches,
        )
        concept_evidence = semantic_map.get("business_concept_evidence") or {}
        validation = {
            "method": "open_vocabulary_independent_aggregate_hypothesis_tests_v1",
            "candidate_count": 0,
            "results": [],
            "validated_concept_count": 0,
            "status": "not_required",
        }
        if concept_evidence.get("hypothesis_count", 0):
            if progress_callback:
                progress_callback({
                    "stage": "independent_hypothesis_validation",
                    "event_type": "validation_started",
                    "message": f"آزمایش مستقل {concept_evidence.get('hypothesis_count', 0)} فرضیه با کوئری‌های تجمیعی فقط‌خواندنی آغاز شد",
                    "status": "running",
                })
            try:
                from app.analysis.business_concept_validator import validate_business_concept_candidates
                validation = validate_business_concept_candidates(
                    connection, concept_evidence, profile, snapshot,
                    timeout=min(settings.sql_query_timeout_seconds, 30),
                    max_candidates=100, max_elapsed_seconds=180,
                )
                concept_evidence["independent_validation"] = validation
                if progress_callback:
                    progress_callback({
                        "stage": "independent_hypothesis_validation",
                        "event_type": "validation_completed",
                        "message": f"آزمایش مستقل پایان یافت؛ {validation.get('candidate_count', 0)} فرضیه بررسی شد، {validation.get('validated_concept_count', 0)} مورد دارای شواهد آماری بود",
                        "status": "running",
                    })
                validation_by_key = {
                    (str(item.get("concept")), str(item.get("table_id"))): item
                    for item in validation.get("results", [])
                }
                for hypothesis in concept_evidence.get("hypotheses", []):
                    if not isinstance(hypothesis, dict):
                        continue
                    result = validation_by_key.get((
                        str(hypothesis.get("concept")), str(hypothesis.get("table_id"))
                    ))
                    if result:
                        hypothesis["independent_validation"] = result
                        hypothesis["validation_status"] = (
                            result.get("hypothesis_test_status")
                            or result.get("status")
                            or "insufficient_evidence"
                        )
                        # Aggregate checks never prove the business interpretation.
                        hypothesis["validated"] = False
                        hypothesis["validated_business_meaning"] = False
            except Exception as exc:
                logger.exception("Independent open-vocabulary concept validation failed")
                validation = {
                    **validation,
                    "status": "failed",
                    "error_type": type(exc).__name__,
                }
                concept_evidence["independent_validation"] = validation
        concept_evidence["inference_status"] = concept_evidence.get("status", "unavailable")
        concept_evidence["validation_status"] = validation.get("status", "not_required")
        return semantic_map, validation
    
    
    
    
    
    
    
    
    
    
    
    
    
    def _persist_database_index(source, snapshot_id, profile, semantic_map):
        from app.analysis.data_profiler import DataProfiler
        from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
        snapshot_record = store.get_snapshot_record(snapshot_id)
        if not snapshot_record:
            raise RuntimeError("Cannot index a missing database snapshot")
        profile_version = str(profile.get("method") or DataProfiler.VERSION)
        semantic_map_version = f"{SEMANTIC_MAP_VERSION}:{profile_version}"
        store.save_database_index(
            source, snapshot_id, profile, semantic_map,
            _catalog_fingerprint(snapshot_record["snapshot"]),
            profile_version, semantic_map_version,
        )
    
    
    def _cached_scan_response(source):
        """Return the last saved scan/index, including caches created by older versions."""
        index = store.get_database_index(source)
        record = store.get_snapshot_record(index["snapshot_id"]) if index else None

        # A stale index pointer must not hide snapshots that are still present.
        if index and record is None:
            index = None

        if not index:
            legacy = store.latest_snapshot_record_for_source(source)
            if legacy:
                from app.analysis.data_profiler import DataProfiler
                from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION

                legacy_profile = store.get_cached_analysis(
                    legacy["id"], "table_profile", DataProfiler.VERSION
                )
                if legacy_profile is None:
                    legacy_profile = store.get_latest_cached_analysis(
                        legacy["id"], "table_profile"
                    )
                if legacy_profile is None:
                    legacy_profile = {}

                legacy_semantic_version = (
                    f"{SEMANTIC_MAP_VERSION}:{legacy_profile.get('method') or DataProfiler.VERSION}"
                )
                legacy_semantic_map = store.get_cached_analysis(
                    legacy["id"], "semantic_map", legacy_semantic_version
                )
                if legacy_semantic_map is None:
                    legacy_semantic_map = store.get_latest_cached_analysis(
                        legacy["id"], "semantic_map"
                    )
                if legacy_semantic_map is None:
                    legacy_semantic_map = {}

                # Promotion is non-destructive: snapshots and old cache rows remain intact.
                store.save_database_index(
                    source, legacy["id"], legacy_profile, legacy_semantic_map,
                    _catalog_fingerprint(legacy["snapshot"]),
                    str(legacy_profile.get("method") or DataProfiler.VERSION),
                    legacy_semantic_version,
                )
                index = store.get_database_index(source)
                record = store.get_snapshot_record(index["snapshot_id"]) if index else None

        if not index or not record:
            return None
        snapshot = record["snapshot"]
        profile = index.get("profile") or {}
        semantic_map = index.get("semantic_map") or {}
        concept_evidence = semantic_map.get("business_concept_evidence") or {}
        lifecycle = semantic_map.get("document_lifecycle_evidence") or {}
        validation = concept_evidence.get("independent_validation") or {}
        return {
            "snapshot_id": index["snapshot_id"],
            "source": snapshot.get("source") or source,
            "index_reused": True,
            "index_generation": index.get("generation", 1),
            "index_updated_at": index.get("updated_at"),
            "business_concept_evidence": _public_business_concept_evidence(concept_evidence),
            "profile_summary": {
                "indexed_table_count": profile.get("indexed_table_count", 0),
                "profiled_table_count": profile.get("profiled_table_count", 0),
                "failed_table_count": profile.get("failed_table_count", 0),
                "truncated": profile.get("truncated", False),
                "truncation_reasons": profile.get("truncation_reasons", []),
                "table_truncated": profile.get("table_truncated", False),
                "column_truncated_table_count": profile.get("column_truncated_table_count", 0),
                "relationship_sampling_truncated": profile.get("relationship_sampling_truncated", False),
                "deep_profile": profile.get("deep_profile", {}),
                "view_profile": profile.get("view_profile_summary", {}),
                "raw_values_disclosed": False,
                "semantic_map_version": index.get("semantic_map_version"),
                "business_concept_hypothesis_count": semantic_map.get("business_concept_hypothesis_count", 0),
                "business_concept_inference_status": concept_evidence.get("inference_status", "not_run"),
                "business_concept_validation_status": concept_evidence.get("validation_status", "not_run"),
                "business_concept_validation_candidate_count": validation.get("candidate_count", 0),
                "business_concept_candidate_table_count": concept_evidence.get("candidate_table_count", 0),
                "business_concept_attempted_batch_count": concept_evidence.get("attempted_batch_count", 0),
                "business_concept_successful_batch_count": concept_evidence.get("successful_batch_count", 0),
                "structural_hypothesis_count": semantic_map.get("structural_hypothesis_count", 0),
                "data_shape_hypothesis_count": semantic_map.get("data_shape_hypothesis_count", 0),
                "document_lifecycle_candidate_count": lifecycle.get("candidate_count", 0),
                "validated_document_transition_count": lifecycle.get("validated_transition_count", 0),
                "business_rule_candidate_count": 0,
                "live_view_validation_count": (snapshot.get("module_live_validation") or {}).get("validated_count", 0),
                "live_view_validation_failures": (snapshot.get("module_live_validation") or {}).get("failed_count", 0),
                "document_lifecycle_evidence": lifecycle,
            },
            "coverage": snapshot.get("coverage", {}),
            "catalog_summary": snapshot.get("catalog_summary", {}),
            "constraint_validation": snapshot.get("constraint_validation", {}),
            "catalog_counts": {
                key: len(value) for key, value in (snapshot.get("catalog") or {}).items()
                if isinstance(value, (list, tuple, dict))
            },
            "unavailable": snapshot.get("unavailable", []),
        }

    def _discover_and_persist_business_rule_candidates(source, snapshot, profile):
        """Run bounded candidate discovery after a complete scan; never block scan publication."""
        try:
            from app.analysis.business_rule_discovery import discover_business_rule_candidates
            from app.analysis.formula_registry import formula_fingerprint
            fingerprint = formula_fingerprint(snapshot)
            store.mark_stale_business_rule_candidates(source, fingerprint)
            candidates = discover_business_rule_candidates(snapshot, profile)
            saved_ids = [
                store.save_business_rule_candidate(
                    source, fingerprint, item["definition"], item["evidence"],
                    item["candidate_name"], item.get("proposed_by", "automated_static_analysis"),
                )
                for item in candidates
            ]
            return len(saved_ids)
        except Exception:
            logger.exception("Automatic business rule candidate discovery failed")
            return 0
    
    
    def scan_database(
        request: ConnectionRequest, resume: bool = False,
        resume_concepts: bool = False, resume_view: bool = False,
    ):
        source_identity = _database_identity(request)
        if not resume_view:
            store.clear_analysis_checkpoints(source_identity, "view_profile_table")
            store.clear_analysis_checkpoints(source_identity, "view_deep_profile_table")
            store.clear_analysis_checkpoints(source_identity, "view_deep_profile_queue")
            _scan_progress({"view_profile_initialized": True})
        connection = None
        scan_stage = "connect"
        try:
            connection = connect(_credentials(request))
            scan_stage = "catalog_inspection"
            _scan_progress({"stage": scan_stage, "status": "running"})
            snapshot = inspect_database(connection)
            scan_stage = "constraint_validation"
            _scan_progress({"stage": scan_stage, "status": "running"})
            snapshot["constraint_validation"] = validate_database_constraints(
                connection, snapshot, timeout=settings.sql_query_timeout_seconds,
            )
            snapshot["source"] = _database_identity(request)
            if not request.force_rebuild:
                active_index = store.get_database_index(source_identity)
                if (_has_complete_change_tracking(snapshot) and active_index
                        and active_index.get("catalog_fingerprint") == _catalog_fingerprint(snapshot)
                        and _deep_profile_queue_complete(active_index.get("profile") or {})
                        and _semantic_map_version_current(active_index)):
                    cached = _cached_scan_response(source_identity)
                    if cached is not None:
                        _scan_progress({
                            "stage": "local_index_reused", "status": "completed",
                            "message": "ساختار دیتابیس تغییر نکرده است؛ ایندکس محلی معتبر بازیابی شد و استنتاج تکرار نشد",
                        })
                        return cached
            # Complete profiling and semantic indexing before publishing a snapshot;
            # a failed scan must not leave a seemingly usable partial snapshot.
            scan_stage = "data_profiling"
            _scan_progress({"stage": scan_stage, "status": "running"})
            profile, incremental_plan = _profile_database_incrementally(
                connection, snapshot, source_identity,
                force_rebuild=request.force_rebuild, resume=resume,
                resume_concepts=resume_concepts,
            )
            scan_stage = "view_data_profiling"
            _scan_progress({"stage": scan_stage, "status": "running"})
            view_profiler = DataProfiler(
                sample_rows=settings.scan_profile_sample_rows,
                query_timeout_seconds=settings.sql_query_timeout_seconds,
                max_elapsed_seconds=settings.scan_view_profile_max_seconds,
                deep_profile_max_tables=500,
                deep_profile_max_columns=40,
                deep_sample_rows=settings.scan_deep_profile_sample_rows,
                deep_profile_max_elapsed_seconds=min(
                    settings.scan_deep_profile_max_seconds, 15
                ),
            )
            view_snapshot = {
                "source": source_identity,
                "catalog": {
                    **snapshot.get("catalog", {}),
                    "table_details": snapshot.get("catalog", {}).get("view_details", []),
                    "foreign_keys": [],
                },
            }
            view_load, view_save, view_queue = _deep_profile_checkpoint_handlers(
                view_snapshot,
                checkpoint_namespace="view_deep_profile_table",
                queue_namespace="view_deep_profile_queue",
            )
            view_table_load, view_table_save = _table_profile_checkpoint_handlers(
                view_snapshot, "view_profile_table"
            )
            view_profile = view_profiler.profile_views(
                connection, snapshot,
                progress_callback=_scan_progress,
                checkpoint_load=view_load,
                checkpoint_save=view_save,
                queue_callback=view_queue,
                fingerprint_context={
                    "profiler_version": DataProfiler.VERSION,
                    "object_type": "VIEW",
                },
                table_checkpoint_load=view_table_load,
                table_checkpoint_save=view_table_save,
            )
            profile["view_profiles"] = view_profile.get("views", [])
            profile["view_identity_map"] = view_profile.get("view_identity_map", {})
            profile["view_profile_summary"] = {
                key: value for key, value in view_profile.items()
                if key not in {"views", "sampling_policy"}
            }
            from app.sqlserver.module_validation import validate_view_definitions
            scan_stage = "module_live_validation"
            _scan_progress({"stage": scan_stage, "status": "running"})
            _scan_progress({"stage": "module_live_validation", "status": "running"})
            snapshot["module_live_validation"] = validate_view_definitions(
                connection, snapshot, timeout=min(settings.sql_query_timeout_seconds, 5)
            )
            from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
            scan_stage = "semantic_map_and_concept_inference"
            _scan_progress({"stage": scan_stage, "status": "running"})
            semantic_map, concept_validation = _build_semantic_map_with_inference(
                connection, profile, snapshot, progress_callback=_scan_progress,
                max_batches=request.max_inference_batches,
                defer_inference=True,
            )
            concept_evidence = semantic_map.get("business_concept_evidence") or {}
            lifecycle_evidence = semantic_map.get("document_lifecycle_evidence") or {
                "candidate_count": 0,
                "validated_transition_count": 0,
                "transitions": [],
                "raw_values_disclosed": False,
            }
            scan_stage = "snapshot_persistence"
            _scan_progress({"stage": scan_stage, "status": "running"})
            snapshot_id = store.save_snapshot(snapshot)
            scan_stage = "business_rule_discovery"
            business_rule_candidate_count = _discover_and_persist_business_rule_candidates(
                snapshot["source"], snapshot, profile
            )
            scan_stage = "profile_cache_persistence"
            store.save_cached_analysis(
                snapshot_id, "table_profile", DataProfiler.VERSION, profile
            )
            semantic_map_version = f"{SEMANTIC_MAP_VERSION}:{profile.get('method')}"
            scan_stage = "semantic_map_cache_persistence"
            store.save_cached_analysis(
                snapshot_id, "semantic_map", semantic_map_version, semantic_map
            )
            _persist_database_index(snapshot["source"], snapshot_id, profile, semantic_map)
            _save_incremental_sync_checkpoint(snapshot["source"], snapshot)
            return {"snapshot_id": snapshot_id, "source": snapshot["source"],
                "business_concept_evidence": _public_business_concept_evidence(concept_evidence),
                "incremental_sync": incremental_plan,
                "profile_summary": {
                    "indexed_table_count": profile["indexed_table_count"],
                    "profiled_table_count": profile["profiled_table_count"],
                    "failed_table_count": profile["failed_table_count"],
                    "truncated": profile["truncated"],
                    "truncation_reasons": profile.get("truncation_reasons", []),
                    "table_truncated": profile.get("table_truncated", False),
                    "column_truncated_table_count": profile.get("column_truncated_table_count", 0),
                    "relationship_sampling_truncated": profile.get("relationship_sampling_truncated", False),
                    "deep_profile": profile.get("deep_profile", {}),
                    "view_profile": profile.get("view_profile_summary", {}),
                    "raw_values_disclosed": profile["raw_values_disclosed"],
                    "semantic_map_version": semantic_map_version,
                    "business_concept_hypothesis_count": semantic_map["business_concept_hypothesis_count"],
                    "business_concept_inference_status": concept_evidence.get("inference_status", "unavailable"),
                    "business_concept_validation_status": concept_evidence.get("validation_status", "not_required"),
                    "business_concept_validation_candidate_count": concept_validation.get("candidate_count", 0),
                    "business_concept_candidate_table_count": concept_evidence.get("candidate_table_count", 0),
                    "business_concept_attempted_batch_count": concept_evidence.get("attempted_batch_count", 0),
                    "business_concept_successful_batch_count": concept_evidence.get("successful_batch_count", 0),
                    "structural_hypothesis_count": semantic_map["structural_hypothesis_count"],
                    "data_shape_hypothesis_count": semantic_map["data_shape_hypothesis_count"],
                    "document_lifecycle_candidate_count": lifecycle_evidence.get("candidate_count", 0),
                    "validated_document_transition_count": lifecycle_evidence.get("validated_transition_count", 0),
                    "business_rule_candidate_count": business_rule_candidate_count,
                    "live_view_validation_count": snapshot["module_live_validation"]["validated_count"],
                    "live_view_validation_failures": snapshot["module_live_validation"]["failed_count"],
                    "document_lifecycle_evidence": lifecycle_evidence,
                },
                "coverage": snapshot["coverage"],
                "catalog_summary": snapshot.get("catalog_summary", {}),
                "constraint_validation": snapshot.get("constraint_validation", {}),
                "catalog_counts": {key: len(value) for key, value in snapshot["catalog"].items()},
                "unavailable": snapshot.get("unavailable", [])}
        except (SqlServerError, ValueError) as exc:
            raise DomainError(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Database scan failed at stage=%s", scan_stage)
            raise DomainError(
                status_code=500,
                detail={
                    "code": "database_scan_failed",
                    "stage": scan_stage,
                    "error_type": type(exc).__name__,
                },
            ) from exc
        finally:
            if connection is not None:
                connection.close()
    
    
    
    
    def _registered_source_credentials(source_id):
        profile = sources.get(source_id)
        if profile is None:
            raise DomainError(status_code=404, detail="منبع موردنظر پیدا نشد.")
        try:
            password = source_credentials.get(source_id)
        except CredentialStoreError as exc:
            raise DomainError(status_code=503, detail="دسترسی به رمز منبع در مخزن امن اعتبارنامه ناموفق بود.") from exc
        if not password:
            raise DomainError(status_code=409, detail="رمز این منبع در مخزن امن اعتبارنامه موجود نیست؛ منبع را دوباره با رمز ثبت کنید.")
        credentials = SqlServerCredentials(
            host=profile["host"], port=profile["port"], database=profile["database"],
            username=profile["username"], password=password, driver=profile["driver"],
            encrypt=profile["encrypt"],
            trust_server_certificate=profile["trust_server_certificate"],
        )
        return profile, credentials
    
    
    def scan_registered_source(
        source_id: str, force_rebuild: bool = False,
        max_inference_batches: int | None = None, resume: bool = False,
        resume_concepts: bool = False, resume_view: bool = False,
    ):
        source_profile = sources.get(source_id)
        if source_profile is None:
            raise DomainError(status_code=404, detail="منبع موردنظر پیدا نشد.")
        source_identity = _database_identity(source_profile)
        if not resume_view:
            store.clear_analysis_checkpoints(source_identity, "view_profile_table")
            store.clear_analysis_checkpoints(source_identity, "view_deep_profile_table")
            store.clear_analysis_checkpoints(source_identity, "view_deep_profile_queue")
            _scan_progress({"view_profile_initialized": True})
        profile, credentials = _registered_source_credentials(source_id)
        connection = None
        try:
            connection = connect(credentials)
            _scan_progress({"stage": "catalog_inspection", "status": "running"})
            snapshot = inspect_database(connection)
            _scan_progress({"stage": "constraint_validation", "status": "running"})
            snapshot["constraint_validation"] = validate_database_constraints(
                connection, snapshot, timeout=settings.sql_query_timeout_seconds,
            )
            snapshot["source"] = _database_identity(profile)
            if not force_rebuild:
                active_index = store.get_database_index(source_identity)
                if (_has_complete_change_tracking(snapshot) and active_index
                        and active_index.get("catalog_fingerprint") == _catalog_fingerprint(snapshot)
                        and _deep_profile_queue_complete(active_index.get("profile") or {})
                        and _semantic_map_version_current(active_index)):
                    cached = _cached_scan_response(source_identity)
                    if cached is not None:
                        _scan_progress({
                            "stage": "local_index_reused", "status": "completed",
                            "message": "ساختار دیتابیس تغییر نکرده است؛ ایندکس محلی معتبر بازیابی شد و استنتاج تکرار نشد",
                        })
                        return cached
            _scan_progress({"stage": "data_profiling", "status": "running"})
            profile_data, incremental_plan = _profile_database_incrementally(
                connection, snapshot, source_identity,
                force_rebuild=force_rebuild, resume=resume,
                resume_concepts=resume_concepts,
            )
            from app.sqlserver.module_validation import validate_view_definitions
            snapshot["module_live_validation"] = validate_view_definitions(
                connection, snapshot, timeout=min(settings.sql_query_timeout_seconds, 5)
            )
            view_profiler = DataProfiler(
                sample_rows=settings.scan_profile_sample_rows,
                query_timeout_seconds=settings.sql_query_timeout_seconds,
                max_elapsed_seconds=settings.scan_view_profile_max_seconds,
                deep_profile_max_tables=500,
                deep_profile_max_columns=40,
                deep_sample_rows=settings.scan_deep_profile_sample_rows,
                deep_profile_max_elapsed_seconds=min(
                    settings.scan_deep_profile_max_seconds, 15
                ),
            )
            view_snapshot = {
                "source": source_identity,
                "catalog": {
                    **snapshot.get("catalog", {}),
                    "table_details": snapshot.get("catalog", {}).get("view_details", []),
                    "foreign_keys": [],
                },
            }
            view_load, view_save, view_queue = _deep_profile_checkpoint_handlers(
                view_snapshot,
                checkpoint_namespace="view_deep_profile_table",
                queue_namespace="view_deep_profile_queue",
            )
            view_table_load, view_table_save = _table_profile_checkpoint_handlers(
                view_snapshot, "view_profile_table"
            )
            view_profile = view_profiler.profile_views(
                connection, snapshot,
                progress_callback=_scan_progress,
                checkpoint_load=view_load,
                checkpoint_save=view_save,
                queue_callback=view_queue,
                fingerprint_context={
                    "profiler_version": DataProfiler.VERSION,
                    "object_type": "VIEW",
                },
                table_checkpoint_load=view_table_load,
                table_checkpoint_save=view_table_save,
            )
            profile_data["view_profiles"] = view_profile.get("views", [])
            profile_data["view_identity_map"] = view_profile.get("view_identity_map", {})
            profile_data["view_profile_summary"] = {
                key: value for key, value in view_profile.items()
                if key not in {"views", "sampling_policy"}
            }
            semantic_map, concept_validation = _build_semantic_map_with_inference(
                connection, profile_data, snapshot, progress_callback=_scan_progress,
                max_batches=max_inference_batches,
                defer_inference=True,
            )
            from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
            concept_evidence = semantic_map.get("business_concept_evidence") or {}
            lifecycle_evidence = semantic_map.get("document_lifecycle_evidence") or {
                "candidate_count": 0,
                "validated_transition_count": 0,
                "transitions": [],
                "raw_values_disclosed": False,
            }
            snapshot_id = store.save_snapshot(snapshot)
            business_rule_candidate_count = _discover_and_persist_business_rule_candidates(
                snapshot["source"], snapshot, profile_data
            )
            store.save_cached_analysis(
                snapshot_id, "table_profile", DataProfiler.VERSION, profile_data
            )
            semantic_map_version = f"{SEMANTIC_MAP_VERSION}:{profile_data.get('method')}"
            store.save_cached_analysis(
                snapshot_id, "semantic_map", semantic_map_version, semantic_map
            )
            _persist_database_index(snapshot["source"], snapshot_id, profile_data, semantic_map)
            _save_incremental_sync_checkpoint(snapshot["source"], snapshot)
            return {
                "snapshot_id": snapshot_id,
                "source": snapshot["source"],
                "business_concept_evidence": concept_evidence,
                "incremental_sync": incremental_plan,
                "profile_summary": {
                    "indexed_table_count": profile_data["indexed_table_count"],
                    "profiled_table_count": profile_data["profiled_table_count"],
                    "failed_table_count": profile_data["failed_table_count"],
                    "truncated": profile_data["truncated"],
                    "truncation_reasons": profile_data.get("truncation_reasons", []),
                    "table_truncated": profile_data.get("table_truncated", False),
                    "column_truncated_table_count": profile_data.get("column_truncated_table_count", 0),
                    "relationship_sampling_truncated": profile_data.get("relationship_sampling_truncated", False),
                    "deep_profile": profile_data.get("deep_profile", {}),
                "view_profile": profile_data.get("view_profile_summary", {}),
                    "raw_values_disclosed": profile_data["raw_values_disclosed"],
                    "semantic_map_version": semantic_map_version,
                    "business_concept_hypothesis_count": semantic_map["business_concept_hypothesis_count"],
                    "business_concept_inference_status": concept_evidence.get("inference_status", "unavailable"),
                    "business_concept_validation_status": concept_evidence.get("validation_status", "not_required"),
                    "business_concept_validation_candidate_count": concept_validation.get("candidate_count", 0),
                    "structural_hypothesis_count": semantic_map["structural_hypothesis_count"],
                    "data_shape_hypothesis_count": semantic_map["data_shape_hypothesis_count"],
                    "document_lifecycle_candidate_count": lifecycle_evidence.get("candidate_count", 0),
                    "validated_document_transition_count": lifecycle_evidence.get("validated_transition_count", 0),
                    "business_rule_candidate_count": business_rule_candidate_count,
                    "live_view_validation_count": snapshot["module_live_validation"]["validated_count"],
                    "live_view_validation_failures": snapshot["module_live_validation"]["failed_count"],
                    "document_lifecycle_evidence": lifecycle_evidence,
                },
                "coverage": snapshot["coverage"],
                "catalog_summary": snapshot.get("catalog_summary", {}),
                "constraint_validation": snapshot.get("constraint_validation", {}),
                "catalog_counts": {key: len(value) for key, value in snapshot["catalog"].items()},
                "unavailable": snapshot.get("unavailable", []),
            }
        except (SqlServerError, ValueError) as exc:
            raise DomainError(status_code=400, detail=str(exc)) from exc
        finally:
            if connection is not None:
                connection.close()
    
    
    def ask_registered_source(source_id: str, request: SourceAskRequest):
        profile, credentials = _registered_source_credentials(source_id)
        identity = _database_identity(profile)
        snapshot_record = store.latest_snapshot_record_for_source(identity)
        if snapshot_record is None:
            raise DomainError(status_code=409, detail="ابتدا همین منبع را اسکن کنید.")
        installed = ollama.health()
        names = {item.get("name") for item in installed.get("models", []) if isinstance(item, dict)}
        if not installed.get("available") or request.model not in names:
            raise DomainError(status_code=400, detail="مدل انتخاب‌شده در Ollama نصب یا در دسترس نیست.")
        connection = None
        try:
            assistant = DatabaseAssistant(
                ollama, request.model,
                max_rows=_saved().get("sql_max_rows", settings.sql_max_rows),
                timeout=_saved().get("sql_query_timeout_seconds", settings.sql_query_timeout_seconds),
                knowledge_store=store, snapshot_id=snapshot_record["id"],
                embedding_model=settings.ollama_embedding_model,
                prompt_budget_tokens=settings.assistant_prompt_budget_tokens,
                sql_repair_max_attempts=settings.sql_repair_max_attempts,
            )
            connection = connect(credentials)
            return assistant.answer(connection, request.question, snapshot_record["snapshot"])
        except (SqlServerError, AssistantError, ValueError) as exc:
            raise DomainError(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Unexpected error while answering registered SQL Server source")
            raise DomainError(
                status_code=500,
                detail=f"خطای داخلی هنگام تحلیل دیتابیس ({type(exc).__name__}).",
            ) from exc
        finally:
            if connection is not None:
                connection.close()
    
    
    def multi_source_report(request: MultiSourceReportRequest):
        if len(set(request.source_ids)) != len(request.source_ids):
            raise DomainError(status_code=400, detail="شناسه منبع تکراری است.")
    
        installed = ollama.health()
        names = {
            item.get("name") for item in installed.get("models", [])
            if isinstance(item, dict)
        }
        if not installed.get("available") or request.model not in names:
            raise DomainError(
                status_code=400,
                detail="مدل انتخاب‌شده در Ollama نصب یا در دسترس نیست.",
            )
    
        results = []
        successful = 0
        failed = 0
        for source_id in request.source_ids:
            profile = sources.get(source_id)
            if profile is None:
                results.append({
                    "source_id": source_id,
                    "status": "unavailable",
                    "error": "منبع موردنظر پیدا نشد.",
                })
                failed += 1
                continue
    
            source_result = {
                "source_id": source_id,
                "display_name": profile["display_name"],
                "source": _database_identity(profile),
            }
            connection = None
            try:
                _, credentials = _registered_source_credentials(source_id)
                snapshot_record = store.latest_snapshot_record_for_source(
                    source_result["source"]
                )
                if snapshot_record is None:
                    source_result.update({
                        "status": "not_scanned",
                        "error": "ابتدا همین منبع را اسکن کنید.",
                    })
                    results.append(source_result)
                    failed += 1
                    continue
    
                connection = connect(credentials)
                assistant = DatabaseAssistant(
                    ollama,
                    request.model,
                    max_rows=_saved().get("sql_max_rows", settings.sql_max_rows),
                    timeout=_saved().get(
                        "sql_query_timeout_seconds", settings.sql_query_timeout_seconds
                    ),
                    knowledge_store=store,
                    snapshot_id=snapshot_record["id"],
                    embedding_model=settings.ollama_embedding_model,
                    prompt_budget_tokens=settings.assistant_prompt_budget_tokens,
                    sql_repair_max_attempts=settings.sql_repair_max_attempts,
                )
                source_answer = assistant.answer(
                    connection, request.question, snapshot_record["snapshot"]
                )
                if isinstance(source_answer, dict):
                    source_answer["aggregation_candidates"] = (
                        describe_aggregate_output_candidates(source_answer)
                    )
                source_result.update({
                    "status": "success",
                    "snapshot_id": snapshot_record["id"],
                    "result": source_answer,
                })
                successful += 1
            except DomainError as exc:
                source_result.update({
                    "status": "unavailable",
                    "error": str(exc.detail),
                })
                failed += 1
            except (SqlServerError, AssistantError, ValueError) as exc:
                source_result.update({
                    "status": "failed",
                    "error": str(exc),
                })
                failed += 1
            except Exception as exc:
                logger.exception(
                    "Unexpected error while generating multi-source report for source %s",
                    source_id,
                )
                source_result.update({
                    "status": "failed",
                    "error": f"خطای داخلی ({type(exc).__name__}).",
                })
                failed += 1
            finally:
                if connection is not None:
                    connection.close()
            results.append(source_result)
    
        semantic_reconciliation = reconcile_source_semantics(results)
        if request.aggregation_contract is not None:
            aggregation = aggregate_confirmed_source_results(
                results,
                request.source_ids,
                request.aggregation_contract.model_dump(),
            )
            aggregation["candidate_semantic_reconciliation"] = semantic_reconciliation
            report_mode = (
                "confirmed_cross_source_aggregate"
                if aggregation.get("aggregation_allowed")
                else "independent_source_sections"
            )
        else:
            aggregation = {
                "status": (
                    "insufficient_sources"
                    if semantic_reconciliation.get("status") == "insufficient_sources"
                    else "requires_contract"
                ),
                "aggregation_allowed": False,
                "execution_status": "not_performed",
                "candidate_semantic_reconciliation": semantic_reconciliation,
                "reason": (
                    semantic_reconciliation["reason"]
                    + " برای تجمیع، قرارداد معنایی صریح و تأیید عدم هم‌پوشانی منابع لازم است."
                ),
            }
            report_mode = "independent_source_sections"
    
        return {
            "question": request.question,
            "report_mode": report_mode,
            "source_count": len(request.source_ids),
            "successful_source_count": successful,
            "failed_source_count": failed,
            "aggregation": aggregation,
            "results": results,
        }
    
    
    def registered_source_knowledge(source_id: str):
        profile = sources.get(source_id)
        if profile is None:
            raise DomainError(status_code=404, detail="منبع موردنظر پیدا نشد.")
        identity = _database_identity(profile)
        record = store.latest_snapshot_record_for_source(identity)
        if record is None:
            raise DomainError(status_code=404, detail="هنوز ساختاری برای این منبع اسکن نشده است.")
    
        snapshot = record["snapshot"]
        profile_data = store.get_cached_analysis(
            record["id"], "table_profile", DataProfiler.VERSION
        )
        profile_summary = None
        business_concept_evidence = None
        if profile_data is not None:
            from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
            semantic_map_version = f"{SEMANTIC_MAP_VERSION}:{profile_data.get('method')}"
            semantic_map = store.get_cached_analysis(
                record["id"], "semantic_map", semantic_map_version
            ) or {}
            business_concept_evidence = _public_business_concept_evidence(semantic_map.get("business_concept_evidence"))
            profile_summary = {
                "indexed_table_count": profile_data.get("indexed_table_count", 0),
                "profiled_table_count": profile_data.get("profiled_table_count", 0),
                "failed_table_count": profile_data.get("failed_table_count", 0),
                "truncated": profile_data.get("truncated", False),
                "truncation_reasons": profile_data.get("truncation_reasons", []),
                "deep_profile": profile_data.get("deep_profile", {}),
                "table_truncated": profile_data.get("table_truncated", False),
                "column_truncated_table_count": profile_data.get("column_truncated_table_count", 0),
                "relationship_sampling_truncated": profile_data.get("relationship_sampling_truncated", False),
                "budget_exhausted": profile_data.get("budget_exhausted", False),
                "processed_table_count": profile_data.get("processed_table_count", 0),
                "raw_values_disclosed": False,
                "semantic_map_version": semantic_map_version,
                "business_concept_hypothesis_count": semantic_map.get(
                    "business_concept_hypothesis_count", 0
                ),
                "business_concept_inference_status": (
                    semantic_map.get("business_concept_evidence") or {}
                ).get("inference_status", "not_run"),
                "business_concept_validation_status": (
                    semantic_map.get("business_concept_evidence") or {}
                ).get("validation_status", "not_run"),
                "structural_hypothesis_count": semantic_map.get(
                    "structural_hypothesis_count", 0
                ),
                "data_shape_hypothesis_count": semantic_map.get(
                    "data_shape_hypothesis_count", 0
                ),
                "document_lifecycle_candidate_count": semantic_map.get("document_lifecycle_evidence", {}).get("candidate_count", 0),
                "validated_document_transition_count": semantic_map.get("document_lifecycle_evidence", {}).get("validated_transition_count", 0),
                "document_lifecycle_evidence": semantic_map.get("document_lifecycle_evidence", {}),
            }
        return {
            **snapshot,
            "snapshot_id": record["id"],
            "profile_summary": profile_summary,
            "business_concept_evidence": business_concept_evidence,
        }
    
    
    def database_knowledge():
        snapshot = store.latest_snapshot()
        if snapshot is None:
            raise DomainError(status_code=404, detail="No database metadata snapshot exists")
        return snapshot
    
    
    def database_profile():
        record = store.latest_snapshot_record()
        if record is None:
            raise DomainError(status_code=404, detail="No database metadata snapshot exists")
        profile = store.get_cached_analysis(
            record["id"], "table_profile", DataProfiler.VERSION
        )
        if profile is None:
            profile = store.get_latest_cached_analysis(record["id"], "table_profile")
        if profile is None:
            raise DomainError(status_code=404, detail="No data profile exists for the latest scan")
        from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
        semantic_map_version = f"{SEMANTIC_MAP_VERSION}:{profile.get('method')}"
        semantic_map = store.get_cached_analysis(
            record["id"], "semantic_map", semantic_map_version
        )
        if semantic_map is None:
            semantic_map = store.get_latest_cached_analysis(record["id"], "semantic_map")
        semantic_map = semantic_map or {}
        return {
            "snapshot_id": record["id"],
            "business_concept_evidence": _public_business_concept_evidence(semantic_map.get("business_concept_evidence")),
            "profile_summary": {
                "indexed_table_count": profile.get("indexed_table_count", 0),
                "profiled_table_count": profile.get("profiled_table_count", 0),
                "failed_table_count": profile.get("failed_table_count", 0),
                "truncated": profile.get("truncated", False),
                "truncation_reasons": profile.get("truncation_reasons", []),
                "deep_profile": profile.get("deep_profile", {}),
                "table_truncated": profile.get("table_truncated", False),
                "column_truncated_table_count": profile.get("column_truncated_table_count", 0),
                "relationship_sampling_truncated": profile.get("relationship_sampling_truncated", False),
                "budget_exhausted": profile.get("budget_exhausted", False),
                "processed_table_count": profile.get("processed_table_count", 0),
                "raw_values_disclosed": False,
                "semantic_map_version": semantic_map_version,
                "business_concept_hypothesis_count": semantic_map.get(
                    "business_concept_hypothesis_count", 0
                ),
                "structural_hypothesis_count": semantic_map.get(
                    "structural_hypothesis_count", 0
                ),
                "data_shape_hypothesis_count": semantic_map.get(
                    "data_shape_hypothesis_count", 0
                ),
                "document_lifecycle_candidate_count": semantic_map.get("document_lifecycle_evidence", {}).get("candidate_count", 0),
                "validated_document_transition_count": semantic_map.get("document_lifecycle_evidence", {}).get("validated_transition_count", 0),
                "document_lifecycle_evidence": semantic_map.get("document_lifecycle_evidence", {}),
            },
        }
    
    
    def validate_business_rule(request: BusinessRuleValidationRequest):
        """Validate a declarative rule against the exact table in the latest database snapshot."""
        source = _database_identity(request)
        record = store.latest_snapshot_record_for_source(source)
        if record is None:
            raise DomainError(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
        from app.analysis.business_rule_dsl import BusinessRuleDslError
        from app.analysis.formula_registry import formula_fingerprint
        try:
            validated = _validate_business_rule_definition(record["snapshot"], request.definition)
        except (BusinessRuleDslError, ValueError) as exc:
            raise DomainError(status_code=422, detail=str(exc)) from exc
        return {
            "valid": True, "validated_definition": validated,
            "schema_fingerprint": formula_fingerprint(record["snapshot"]),
            "snapshot_id": record["id"], "execution_ready": False,
            "status": "validation_only",
        }
    
    
    def create_business_rule_candidate(request: BusinessRuleCandidateRequest):
        """Store a validated hypothesis; candidates are never executable before approval."""
        source = _database_identity(request)
        record = store.latest_snapshot_record_for_source(source)
        if record is None:
            raise DomainError(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
        from app.analysis.business_rule_dsl import BusinessRuleDslError
        from app.analysis.formula_registry import formula_fingerprint
        try:
            validated = _validate_business_rule_definition(record["snapshot"], request.definition)
            fingerprint = formula_fingerprint(record["snapshot"])
            candidate_id = store.save_business_rule_candidate(
                source, fingerprint, validated, request.evidence,
                request.candidate_name, request.proposed_by,
            )
        except (BusinessRuleDslError, ValueError) as exc:
            raise DomainError(status_code=422, detail=str(exc)) from exc
        return {
            "saved": True, "candidate_id": candidate_id, "status": "candidate",
            "execution_ready": False, "schema_fingerprint": fingerprint,
            "snapshot_id": record["id"],
        }
    
    
    def list_business_rule_candidates(host: str, database: str, port: int = 1433):
        source = {"host": host, "port": port, "database": database}
        record = store.latest_snapshot_record_for_source(source)
        if record is None:
            raise DomainError(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
        from app.analysis.formula_registry import formula_fingerprint
        fingerprint = formula_fingerprint(record["snapshot"])
        current = store.get_business_rule_candidates(source, fingerprint)
        stale = store.get_business_rule_candidates(source, statuses=("stale",))
        return {
            "candidates": current + stale,
            "schema_fingerprint": fingerprint, "snapshot_id": record["id"],
        }
    
    
    def approve_business_rule_candidate(candidate_id: int, request: BusinessRuleApprovalRequest):
        source = _database_identity(request)
        record = store.latest_snapshot_record_for_source(source)
        if record is None:
            raise DomainError(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
        from app.analysis.business_rule_dsl import BusinessRuleDslError
        from app.analysis.formula_registry import formula_fingerprint
        fingerprint = formula_fingerprint(record["snapshot"])
        candidates = store.get_business_rule_candidates(source, statuses=("candidate",))
        candidate = next((item for item in candidates if item["id"] == candidate_id), None)
        if candidate is None:
            raise DomainError(status_code=404, detail="business_rule_candidate_not_found")
        if candidate["schema_fingerprint"] != fingerprint:
            store.set_business_rule_candidate_status(
                source, candidate_id, candidate["schema_fingerprint"], "stale"
            )
            raise DomainError(status_code=409, detail="business_rule_candidate_schema_changed")
        try:
            _validate_business_rule_definition(record["snapshot"], candidate["definition"])
        except (BusinessRuleDslError, ValueError) as exc:
            store.set_business_rule_candidate_status(
                source, candidate_id, fingerprint, "stale"
            )
            raise DomainError(status_code=409, detail="business_rule_candidate_requires_revalidation") from exc
        if not store.set_business_rule_candidate_status(
            source, candidate_id, fingerprint, "approved", request.approved_by
        ):
            raise DomainError(status_code=409, detail="business_rule_candidate_state_changed")
        return {
            "approved": True, "candidate_id": candidate_id,
            "status": "approved", "execution_ready": False,
        }
    
    
    def get_business_formulas(host: str, database: str, port: int = 1433):
        source = {"host": host, "port": port, "database": database}
        record = store.latest_snapshot_record_for_source(source)
        if record is None:
            raise DomainError(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
        from app.analysis.formula_registry import formula_fingerprint
        fingerprint = formula_fingerprint(record["snapshot"])
        return {
            "formulas": store.get_business_formulas(source, fingerprint),
            "schema_fingerprint": fingerprint,
            "snapshot_id": record["id"],
        }
    
    
    def save_business_formula(request: BusinessFormulaRequest):
        source = _database_identity(request)
        record = store.latest_snapshot_record_for_source(source)
        if record is None:
            raise DomainError(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
        snapshot = record["snapshot"]
        catalog = snapshot.get("catalog", {})
        schema_key, table_key = request.schema_name.casefold(), request.table_name.casefold()
        table_exists = any(
            str(item.get("schema_name") or "").casefold() == schema_key
            and str(item.get("name") or item.get("table_name") or "").casefold() == table_key
            for item in catalog.get("objects", []) + catalog.get("table_details", [])
        )
        if not table_exists:
            raise DomainError(status_code=422, detail="جدول در snapshot فعلی دیتابیس پیدا نشد.")
        available_columns = [
            item.get("column_name") for item in catalog.get("columns", [])
            if str(item.get("schema_name") or "").casefold() == schema_key
            and str(item.get("object_name") or "").casefold() == table_key
            and item.get("column_name")
        ]
        from app.analysis.formula_registry import (
            FormulaDefinitionError, formula_fingerprint, parse_formula,
        )
        try:
            parsed = parse_formula(request.expression, available_columns)
            fingerprint = formula_fingerprint(snapshot)
            formula_id = store.save_business_formula(
                source, fingerprint, request.schema_name, request.table_name,
                request.formula_name, parsed["expression"],
                parsed["referenced_columns"], request.note,
            )
            saved_formula = next(
                item for item in store.get_business_formulas(source, fingerprint)
                if item["id"] == formula_id
            )
            return {
                "saved": True,
                "formula_id": formula_id,
                "formula": {
                    **saved_formula,
                    **parsed,
                    "status": "user_confirmed",
                    "versioned": True,
                },
            }
        except (FormulaDefinitionError, ValueError) as exc:
            raise DomainError(status_code=422, detail=str(exc)) from exc
    
    
    def get_semantic_memory(host: str, database: str, port: int = 1433):
        try:
            return {"corrections": store.get_semantic_corrections({
                "host": host, "port": port, "database": database,
            })}
        except ValueError as exc:
            raise DomainError(status_code=400, detail=str(exc)) from exc
    
    
    def save_semantic_memory(request: SemanticCorrectionRequest):
        source = _database_identity(request)
        try:
            correction_id = store.save_semantic_correction(
                source, request.object_type, request.object_key,
                request.confirmed_role, request.note,
            )
            return {
                "saved": True,
                "correction_id": correction_id,
                "corrections": store.get_semantic_corrections(source),
            }
        except ValueError as exc:
            raise DomainError(status_code=400, detail=str(exc)) from exc
    
    
    def run_limited_concept_inference(request: ConceptInferenceRequest):
        """Run bounded inference against an already persisted profile, without rescanning SQL."""
        snapshot_record = store.latest_snapshot_record_for_source(_database_identity(request))
        if snapshot_record is None:
            raise DomainError(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
        profile = store.get_cached_analysis(
            snapshot_record["id"], "table_profile", DataProfiler.VERSION
        )
        if not isinstance(profile, dict) or not profile.get("tables"):
            raise DomainError(
                status_code=409,
                detail="پروفایل ذخیره‌شده برای این دیتابیس موجود نیست؛ ابتدا اسکن کامل پروفایل را اجرا کنید.",
            )
        connection = None
        try:
            connection = connect(_credentials(request))
            semantic_map, validation = _build_semantic_map_with_inference(
                connection, profile, snapshot_record["snapshot"],
                progress_callback=_scan_progress,
                max_batches=request.max_inference_batches,
            )
            evidence = semantic_map.get("business_concept_evidence") or {}
            if evidence.get("status") in {"completed", "partial"}:
                from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
                semantic_map_version = (
                    f"{SEMANTIC_MAP_VERSION}:{profile.get('method')}"
                )
                store.save_cached_analysis(
                    snapshot_record["id"], "semantic_map",
                    semantic_map_version, semantic_map,
                )
                _persist_database_index(
                    _database_identity(request), snapshot_record["id"],
                    profile, semantic_map,
                )
            return {
                "snapshot_id": snapshot_record["id"],
                "inference": _public_business_concept_evidence(evidence),
                "independent_validation": validation,
            }
        except (SqlServerError, AssistantError, ValueError) as exc:
            raise DomainError(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Bounded concept inference failed")
            raise DomainError(
                status_code=500,
                detail={
                    "code": "concept_inference_failed",
                    "error_type": type(exc).__name__,
                },
            ) from exc
        finally:
            if connection is not None:
                connection.close()
    
    
    def ask_database(request: AskRequest):
        snapshot_record = store.latest_snapshot_record_for_source(_database_identity(request))
        if snapshot_record is None:
            raise DomainError(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
        snapshot_id = snapshot_record["id"]
        snapshot = snapshot_record["snapshot"]
        installed = ollama.health()
        names = {item.get("name") for item in installed.get("models", []) if isinstance(item, dict)}
        if not installed.get("available") or request.model not in names:
            raise DomainError(status_code=400, detail="مدل انتخاب‌شده در Ollama نصب یا در دسترس نیست.")
        connection = None
        try:
            assistant = DatabaseAssistant(ollama, request.model,
                max_rows=_saved().get("sql_max_rows", settings.sql_max_rows),
                timeout=_saved().get("sql_query_timeout_seconds", settings.sql_query_timeout_seconds),
                knowledge_store=store, snapshot_id=snapshot_id,
                embedding_model=settings.ollama_embedding_model,
                prompt_budget_tokens=settings.assistant_prompt_budget_tokens,
                sql_repair_max_attempts=settings.sql_repair_max_attempts)
            # Semantic discovery always performs live read-only SQL validation, even
            # when its profiling snapshot and model analysis are cached.
            connection = connect(_credentials(request))
            return assistant.answer(connection, request.question, snapshot)
        except (SqlServerError, AssistantError, ValueError) as exc:
            raise DomainError(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Unexpected error while answering database question")
            raise DomainError(
                status_code=500,
                detail=f"خطای داخلی هنگام تحلیل دیتابیس ({type(exc).__name__}). جزئیات کامل در گزارش اجرای سرور ثبت شد.",
            ) from exc
        finally:
            if connection is not None:
                connection.close()
    handlers = {
        "scan_database": scan_database,
        "scan_registered_source": scan_registered_source,
        "ask_registered_source": ask_registered_source,
        "multi_source_report": multi_source_report,
        "registered_source_knowledge": registered_source_knowledge,
        "database_knowledge": database_knowledge,
        "database_profile": database_profile,
        "validate_business_rule": validate_business_rule,
        "create_business_rule_candidate": create_business_rule_candidate,
        "list_business_rule_candidates": list_business_rule_candidates,
        "approve_business_rule_candidate": approve_business_rule_candidate,
        "get_business_formulas": get_business_formulas,
        "save_business_formula": save_business_formula,
        "get_semantic_memory": get_semantic_memory,
        "save_semantic_memory": save_semantic_memory,
        "run_limited_concept_inference": run_limited_concept_inference,
        "ask_database": ask_database,
    }
    helpers = {
        "_deep_profile_checkpoint_handlers": _deep_profile_checkpoint_handlers,
        "_profile_database": _profile_database,
        "_invalidate_concept_inference_batches": _invalidate_concept_inference_batches,
        "_profile_database_incrementally": _profile_database_incrementally,
        "_save_incremental_sync_checkpoint": _save_incremental_sync_checkpoint,
        "_scan_progress": _scan_progress,
        "_replace_ollama": _replace_ollama,
        "_saved": _saved,
        "_password": _password,
        "_credentials": _credentials,
        "_build_semantic_map_with_inference": _build_semantic_map_with_inference,
        "_persist_database_index": _persist_database_index,
        "_cached_scan_response": _cached_scan_response,
        "_discover_and_persist_business_rule_candidates": _discover_and_persist_business_rule_candidates,
        "_registered_source_credentials": _registered_source_credentials,
    }

    # Rebind helper names to late-bound proxies so runtime overrides remain effective.
    _deep_profile_checkpoint_handlers = _ModuleProxy(module, "_deep_profile_checkpoint_handlers")
    _profile_database = _ModuleProxy(module, "_profile_database")
    _invalidate_concept_inference_batches = _ModuleProxy(module, "_invalidate_concept_inference_batches")
    _profile_database_incrementally = _ModuleProxy(module, "_profile_database_incrementally")
    _save_incremental_sync_checkpoint = _ModuleProxy(module, "_save_incremental_sync_checkpoint")
    _scan_progress = _ModuleProxy(module, "_scan_progress")
    _replace_ollama = _ModuleProxy(module, "_replace_ollama")
    _saved = _ModuleProxy(module, "_saved")
    _password = _ModuleProxy(module, "_password")
    _credentials = _ModuleProxy(module, "_credentials")
    _build_semantic_map_with_inference = _ModuleProxy(module, "_build_semantic_map_with_inference")
    _persist_database_index = _ModuleProxy(module, "_persist_database_index")
    _cached_scan_response = _ModuleProxy(module, "_cached_scan_response")
    _discover_and_persist_business_rule_candidates = _ModuleProxy(module, "_discover_and_persist_business_rule_candidates")
    scan_database = _ModuleProxy(module, "scan_database")
    _registered_source_credentials = _ModuleProxy(module, "_registered_source_credentials")
    scan_registered_source = _ModuleProxy(module, "scan_registered_source")
    ask_registered_source = _ModuleProxy(module, "ask_registered_source")
    multi_source_report = _ModuleProxy(module, "multi_source_report")
    registered_source_knowledge = _ModuleProxy(module, "registered_source_knowledge")
    database_knowledge = _ModuleProxy(module, "database_knowledge")
    database_profile = _ModuleProxy(module, "database_profile")
    validate_business_rule = _ModuleProxy(module, "validate_business_rule")
    create_business_rule_candidate = _ModuleProxy(module, "create_business_rule_candidate")
    list_business_rule_candidates = _ModuleProxy(module, "list_business_rule_candidates")
    approve_business_rule_candidate = _ModuleProxy(module, "approve_business_rule_candidate")
    get_business_formulas = _ModuleProxy(module, "get_business_formulas")
    save_business_formula = _ModuleProxy(module, "save_business_formula")
    get_semantic_memory = _ModuleProxy(module, "get_semantic_memory")
    save_semantic_memory = _ModuleProxy(module, "save_semantic_memory")
    run_limited_concept_inference = _ModuleProxy(module, "run_limited_concept_inference")
    ask_database = _ModuleProxy(module, "ask_database")
    return handlers, helpers
