import hashlib
import inspect
import json
import logging
import threading
import uuid
from pathlib import Path
from typing import Literal

import keyring
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.config import get_settings
from app.credentials import CredentialStore, CredentialStoreError
from app.sources import SourceRegistry
from app.analysis.data_profiler import DataProfiler, deep_profile_table_key
from app.analysis.multi_source_reconciliation import (
    aggregate_confirmed_source_results,
    describe_aggregate_output_candidates,
    reconcile_source_semantics,
)
from app.analysis.business_rule_validator import validate_database_constraints
from app.hardware import detect_hardware, recommend_model
from app.knowledge import KnowledgeStore
from app.ollama import OllamaClient
from app.services.assistant import AssistantError, DatabaseAssistant
from app.settings_store import SettingsStore
from app.scan_jobs import ScanJobStore
from app.sqlserver import SqlServerCredentials, SqlServerError, connect, inspect_database

logger = logging.getLogger("ai_reporter")
settings = get_settings()
app = FastAPI(title="AI-Reporter", version="0.3.0")
ollama = OllamaClient(settings.ollama_base_url, settings.ollama_timeout_seconds)
store = KnowledgeStore(settings.knowledge_db_path)
preferences = SettingsStore(settings.knowledge_db_path)
sources = SourceRegistry(settings.knowledge_db_path)
source_credentials = CredentialStore()
STATIC_DIR = Path(__file__).parent / "static"

CREDENTIAL_SERVICE = "AI-Reporter/SQLServer"

# Scan progress is thread-local; job state is durable across server restarts.
_scan_context = threading.local()
_scan_jobs = ScanJobStore(
    settings.knowledge_db_path.with_name("scan_jobs.sqlite3"),
    legacy_path=settings.knowledge_db_path,
)
_scan_jobs_lock = threading.Lock()


def _deep_profile_checkpoint_handlers(snapshot, table_keys=None):
    source = snapshot.get("source") or {}
    catalog_fingerprint = _catalog_fingerprint(snapshot) if table_keys is None else ""
    queue_initialized = False
    candidate_table_keys = []

    def load(unit_key, fingerprint):
        return store.get_analysis_checkpoint(
            source, "deep_profile_table", unit_key, fingerprint
        )

    def save(unit_key, fingerprint, payload):
        store.save_analysis_checkpoint(
            source, "deep_profile_table", unit_key, fingerprint, payload
        )

    def publish_queue(payload):
        nonlocal queue_initialized, candidate_table_keys
        # A partial incremental pass must never prune checkpoints for untouched tables.
        if table_keys is None:
            if "candidate_table_keys" in payload:
                candidate_table_keys = list(payload["candidate_table_keys"])
                if not queue_initialized:
                    store.prune_analysis_checkpoints(
                        source, "deep_profile_table", candidate_table_keys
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
                source, "deep_profile_queue", "queue", catalog_fingerprint, persisted,
                status=queue_status,
            )

    return load, save, publish_queue if table_keys is None else None


def _profile_database(connection, snapshot, table_keys=None):
    profiler = DataProfiler()
    method = profiler.profile
    parameters = inspect.signature(method).parameters
    kwargs = {}
    if "progress_callback" in parameters:
        kwargs["progress_callback"] = _scan_progress
    if table_keys is not None and "table_keys" in parameters:
        kwargs["table_keys"] = table_keys
    elif table_keys is not None:
        raise RuntimeError("The installed profiler does not support selected-table profiling")
    if {"checkpoint_load", "checkpoint_save"} <= set(parameters):
        load, save, queue = _deep_profile_checkpoint_handlers(snapshot, table_keys)
        kwargs.update({
            "checkpoint_load": load,
            "checkpoint_save": save,
            "queue_callback": queue,
            "fingerprint_context": {"profiler_version": DataProfiler.VERSION},
        })
    return method(connection, snapshot, **kwargs)


def _invalidate_concept_inference_batches(source, previous_profile, merged_profile, plan):
    """Invalidate only stable inference batches touched by changed/new/deleted tables."""
    from app.analysis.autonomous_concept_discovery import concept_inference_batch_key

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
            affected.add(concept_inference_batch_key(table_id))
    for key in deleted_keys:
        table_id = previous_ids.get(key)
        if table_id:
            affected.add(concept_inference_batch_key(table_id))
    if affected:
        store.clear_analysis_checkpoint_units(
            source, "concept_inference_batch", sorted(affected)
        )


def _profile_database_incrementally(connection, snapshot, source, force_rebuild=False):
    """Reuse unchanged table profiles only when SQL Server Change Tracking proves safety."""
    from app.analysis.incremental_profile import (
        IncrementalProfileMergeError, merge_incremental_profiles,
    )
    from app.sqlserver.incremental_sync import (
        _tracking_state, _tracking_tables, build_incremental_plan,
        detect_changed_table_ids,
    )

    def full_profile(reason):
        # Without a safe incremental Change Tracking plan, prior table samples
        # and semantic inference batches cannot be trusted.
        store.clear_analysis_checkpoints(source, "deep_profile_table")
        store.clear_analysis_checkpoints(source, "concept_inference_batch")
        _scan_progress({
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

    tracking = _tracking_state(snapshot)
    tracked_tables = _tracking_tables(snapshot)
    if tracking is None or tracked_tables is None:
        return full_profile("change_tracking_unavailable_or_incomplete")

    try:
        changed_ids = detect_changed_table_ids(
            connection,
            tracked_tables,
            previous_state.get("current_version"),
            batch_size=100,
            timeout=min(_sql_timeout(), 10),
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
    if selected_keys:
        changed_unit_keys = [deep_profile_table_key(schema, table) for schema, table in selected_keys]
        store.clear_analysis_checkpoint_units(
            source, "deep_profile_table", changed_unit_keys
        )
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

    _invalidate_concept_inference_batches(
        source, active_index.get("profile") or {}, merged, plan
    )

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
    from app.sqlserver.incremental_sync import _tracking_state, _tracking_tables

    tracking = _tracking_state(snapshot)
    tables = _tracking_tables(snapshot)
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
    callback = getattr(_scan_context, "progress_callback", None)
    if callback:
        callback(event)


def _update_scan_job(job_id, event):
    with _scan_jobs_lock:
        job = _scan_jobs.get(job_id)
        if not job:
            return
        if event.get("table_queue") is not None:
            job["remaining_tables"] = list(event["table_queue"])
            job["total_tables"] = int(event.get("total_tables") or len(job["remaining_tables"]))
        current = event.get("current_table")
        if current:
            job["current_table"] = current
        completed = event.get("completed_table")
        if completed:
            remaining = job.get("remaining_tables", [])
            try:
                remaining.remove(completed)
            except ValueError:
                pass
            job.setdefault("checked_tables", []).append(completed)
            job["current_table"] = None
        job.update({
            key: value for key, value in event.items()
            if key not in {"table_queue", "current_table"}
        })
        message = event.get("message")
        if message:
            job.setdefault("events", []).append({
                "stage": event.get("stage", job.get("stage")),
                "message": str(message)[:500],
                "event_type": event.get("event_type", "progress"),
                "updated": __import__("time").time(),
            })
            job["events"] = job["events"][-250:]
        job["checked_table_count"] = len(job.get("checked_tables", []))
        job["remaining_table_count"] = len(job.get("remaining_tables", []))
        job["updated"] = __import__("time").time()
        _scan_jobs.save(job_id, job)


def _run_scan_job(job_id, runner):
    def publish(event):
        _update_scan_job(job_id, event)
    _scan_context.progress_callback = publish
    try:
        publish({"stage": "starting", "status": "running"})
        result = runner()
        with _scan_jobs_lock:
            job = _scan_jobs.get(job_id)
            if job is not None:
                job.update({
                    "status": "completed", "stage": "completed",
                    "result": result, "error": None,
                })
                _scan_jobs.save(job_id, job)
    except Exception as exc:
        logger.exception("Scan job %s failed", job_id)
        detail = getattr(exc, "detail", None)
        with _scan_jobs_lock:
            job = _scan_jobs.get(job_id)
            if job is not None:
                job.update({
                    "status": "failed", "stage": "failed",
                    "error": str(detail or exc), "error_type": type(exc).__name__,
                })
                _scan_jobs.save(job_id, job)
    finally:
        _scan_context.progress_callback = None


def _start_scan_job(runner):
    job_id = uuid.uuid4().hex
    with _scan_jobs_lock:
        # Keep only a small, recent in-memory window; no scan history is written.
        completed = [
            key for key, value in _scan_jobs.items()
            if value.get("status") in {"completed", "failed"}
        ]
        for key in completed[:-8]:
            _scan_jobs.pop(key, None)
        _scan_jobs.prune(keep=100)
        _scan_jobs[job_id] = {
            "job_id": job_id, "status": "queued", "stage": "queued",
            "checked_tables": [], "remaining_tables": [],
            "checked_table_count": 0, "remaining_table_count": 0,
            "total_tables": 0, "events": [], "updated": __import__("time").time(),
        }
    # A running scan must not be abandoned during normal interpreter shutdown.
    # The durable job record still marks work interrupted after an abrupt OS/process kill.
    threading.Thread(
        target=_run_scan_job, args=(job_id, runner), daemon=False,
        name="ai-reporter-scan-" + job_id[:8],
    ).start()
    return {"job_id": job_id, "status": "queued"}


@app.get("/api/scan-jobs/{job_id}")
def get_scan_job(job_id: str):
    with _scan_jobs_lock:
        job = _scan_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="اسکن موردنظر پیدا نشد یا منقضی شده است.")
        return dict(job)




class ConnectionRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str | None = Field(default=None, max_length=1024)
    driver: str = Field(default="ODBC Driver 18 for SQL Server", max_length=128)
    encrypt: bool | None = None
    trust_server_certificate: bool | None = None
    force_rebuild: bool = False
    max_inference_batches: int | None = Field(default=None, ge=1, le=50)


class AskRequest(ConnectionRequest):
    model: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=4000)


class ConceptInferenceRequest(ConnectionRequest):
    max_inference_batches: int = Field(default=0, ge=0, le=50)


class SourceRequest(BaseModel):
    display_name: str = Field(default="", max_length=200)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)
    driver: str = Field(default="ODBC Driver 18 for SQL Server", max_length=128)
    encrypt: bool = True
    trust_server_certificate: bool = False


class SourceAskRequest(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=4000)


class MultiSourceSourceMapping(BaseModel):
    source_id: str = Field(min_length=1, max_length=128)
    measure_column: str = Field(min_length=1, max_length=256)
    dimension_columns: dict[str, str] = Field(default_factory=dict)
    unit: str = Field(min_length=1, max_length=128)
    currency: str = Field(min_length=1, max_length=64)
    scale: str = Field(min_length=1, max_length=64)
    time_grain: str = Field(min_length=1, max_length=64)
    measure_grain: str = Field(min_length=1, max_length=128)
    confirmation_note: str = Field(min_length=5, max_length=1000)


class MultiSourceAggregationContract(BaseModel):
    measure_label: str = Field(min_length=1, max_length=128)
    source_mappings: list[MultiSourceSourceMapping] = Field(min_length=2, max_length=10)
    disjoint_sources_confirmed: bool = False
    disjointness_note: str = Field(default="", max_length=2000)


class MultiSourceReportRequest(BaseModel):
    source_ids: list[str] = Field(min_length=2, max_length=10)
    model: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=4000)
    aggregation_contract: MultiSourceAggregationContract | None = None


class SemanticCorrectionRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    object_type: Literal["table", "column", "relationship"]
    object_key: str = Field(min_length=1, max_length=512)
    confirmed_role: str = Field(min_length=1, max_length=128)
    note: str = Field(default="", max_length=2000)


class BusinessFormulaRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    schema_name: str = Field(min_length=1, max_length=128)
    table_name: str = Field(min_length=1, max_length=128)
    formula_name: str = Field(min_length=1, max_length=128)
    expression: str = Field(min_length=1, max_length=1000)
    note: str = Field(default="", max_length=2000)

class BusinessRuleValidationRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    definition: dict

class BusinessRuleCandidateRequest(BusinessRuleValidationRequest):
    candidate_name: str = Field(min_length=1, max_length=128)
    evidence: dict | list = Field(default_factory=dict)
    proposed_by: str = Field(default="automated_analysis", max_length=128)


class BusinessRuleApprovalRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    approved_by: str = Field(default="user", min_length=1, max_length=128)


class PreferencesRequest(BaseModel):
    host: str = Field(default="", max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(default="", max_length=128)
    username: str = Field(default="", max_length=128)
    password: str | None = Field(default=None, max_length=1024)
    driver: str = Field(default="ODBC Driver 18 for SQL Server", max_length=128)
    encrypt: bool = True
    trust_server_certificate: bool = False
    model: str = Field(default="", max_length=200)
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", max_length=500)
    ollama_timeout_seconds: int = Field(default=120, ge=5, le=600)
    ollama_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    ollama_num_ctx: int = Field(default=8192, ge=2048, le=131072)
    ollama_max_output_tokens: int = Field(default=8192, ge=256, le=8192)
    ollama_embedding_model: str = Field(default="", max_length=200)
    concept_inference_enabled: bool = True
    qwen3_thinking_enabled: bool = True
    concept_inference_max_batches: int = Field(default=0, ge=0, le=50)
    sql_query_timeout_seconds: int = Field(default=30, ge=1, le=300)
    sql_max_rows: int = Field(default=500, ge=1, le=10000)


def _vault():
    backend = keyring.get_keyring()
    if getattr(backend, "priority", 0) <= 0:
        raise HTTPException(status_code=503,
            detail="ذخیره امن رمز عبور در سیستم‌عامل در دسترس نیست؛ رمز عبور ذخیره نشد.")
    return keyring


def _saved():
    return preferences.load()


def _ollama_client_from_preferences(values=None):
    values = values if isinstance(values, dict) else _saved()
    return OllamaClient(
        values.get("ollama_base_url", settings.ollama_base_url),
        values.get("ollama_timeout_seconds", settings.ollama_timeout_seconds),
        temperature=values.get("ollama_temperature", 0.0),
        num_ctx=values.get("ollama_num_ctx", 8192),
        max_output_tokens=values.get("ollama_max_output_tokens", 8192),
        thinking_enabled=values.get("qwen3_thinking_enabled", True),
    )


def _effective_inference_batches(requested=None):
    if requested is not None:
        return requested or None
    configured = _saved().get("concept_inference_max_batches", 0)
    try:
        configured = int(configured)
    except (TypeError, ValueError):
        configured = 0
    return configured if configured > 0 else None


# Load persisted model settings during application startup, not only after /api/health.
ollama = _ollama_client_from_preferences()


def _sql_timeout():
    try:
        return max(1, min(300, int(_saved().get("sql_query_timeout_seconds", settings.sql_query_timeout_seconds))))
    except (TypeError, ValueError):
        return settings.sql_query_timeout_seconds


def _password(explicit=None):
    if explicit:
        return explicit
    try:
        return _vault().get_password(CREDENTIAL_SERVICE, "sqlserver-password")
    except HTTPException:
        return None


def _credentials(request):
    saved = _saved()
    password = _password(request.password)
    if not password:
        raise HTTPException(status_code=400, detail="رمز عبور وارد یا در تنظیمات ذخیره نشده است.")
    return SqlServerCredentials(host=request.host, port=request.port,
        database=request.database, username=request.username, password=password,
        driver=request.driver,
        encrypt=(request.encrypt if request.encrypt is not None else saved.get("encrypt", settings.sql_encrypt)),
        trust_server_certificate=(request.trust_server_certificate if request.trust_server_certificate is not None else saved.get("trust_server_certificate", settings.sql_trust_server_certificate)))


def _database_identity(request):
    """Return a stable database identity from API models or registry profiles."""
    get_value = request.get if isinstance(request, dict) else lambda key: getattr(request, key)
    return {
        "host": get_value("host").casefold(),
        "port": get_value("port"),
        "database": get_value("database"),
    }


def _validate_business_rule_definition(snapshot, definition):
    """Bind a declarative rule to one exact table and its current catalog columns."""
    scope = definition.get("scope") if isinstance(definition, dict) else None
    if not isinstance(scope, dict):
        raise ValueError("business_rule_scope_required")
    schema_key = str(scope.get("schema") or "").casefold()
    table_key = str(scope.get("table") or "").casefold()
    catalog = (snapshot or {}).get("catalog", {})
    table_exists = any(
        str(item.get("schema_name") or "").casefold() == schema_key
        and str(item.get("name") or item.get("table_name") or "").casefold() == table_key
        for item in catalog.get("objects", []) + catalog.get("table_details", [])
        if isinstance(item, dict)
    )
    if not table_exists:
        raise ValueError("business_rule_scope_not_in_current_catalog")
    available_columns = {
        str(item.get("column_name")): str(item.get("data_type") or "").casefold()
        for item in catalog.get("columns", [])
        if isinstance(item, dict)
        and str(item.get("schema_name") or "").casefold() == schema_key
        and str(item.get("object_name") or "").casefold() == table_key
        and item.get("column_name")
    }
    from app.analysis.business_rule_dsl import validate_business_rule_dsl
    return validate_business_rule_dsl(definition, available_columns)


def _build_semantic_map_with_inference(
    connection, profile, snapshot, progress_callback=None, max_batches=None,
):
    """Run bounded scan-time concept inference and independent SQL validation."""
    saved_settings = _saved()
    inference_enabled = bool(saved_settings.get("concept_inference_enabled", True))
    ollama_client = _ollama_client_from_preferences(saved_settings)
    ollama_status = ollama_client.health()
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
        ollama=ollama_client if inference_enabled and ollama_status.get("available") else None,
        model=scan_model if inference_enabled else None,
        progress_callback=progress_callback,
        checkpoint_load=load_checkpoint,
        checkpoint_save=save_checkpoint,
        max_batches=max_batches,
    )
    concept_evidence = semantic_map.get("business_concept_evidence") or {}
    if not inference_enabled:
        concept_evidence.update({
            "status": "disabled",
            "inference_status": "disabled",
            "model": scan_model,
            "hypotheses": [],
            "concepts": {},
            "hypothesis_count": 0,
            "disabled_reason": "concept_inference_disabled_in_settings",
        })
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
                timeout=min(_sql_timeout(), 30),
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


def _public_business_concept_evidence(evidence):
    """Expose compact hypothesis evidence without returning the full database profile."""
    if not isinstance(evidence, dict):
        return {}
    public_fields = (
        "method", "status", "model", "hypotheses", "concepts",
        "hypothesis_count", "validated_concept_count", "raw_values_disclosed",
        "attempted_batch_count", "successful_batch_count", "candidate_table_count",
        "available_batch_count", "processed_batch_count",
        "raw_hypothesis_count", "rejected_hypothesis_count", "rejection_reasons",
        "zero_hypothesis_batch_count", "rejected_only_batch_count",
        "truncated_response_count", "prompt_eval_token_count", "response_eval_token_count",
        "selection", "limitations", "errors", "independent_validation",
        "inference_status", "validation_status",
    )
    return {key: evidence[key] for key in public_fields if key in evidence}



def _catalog_fingerprint(snapshot):
    """Stable structural fingerprint used to version the local knowledge index."""
    catalog = (snapshot or {}).get("catalog") or {}
    encoded = json.dumps(catalog, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _semantic_map_cache_version(profile_version):
    """Bind cached semantic output to every setting that can change its contents."""
    saved = _saved()
    relevant = {
        "model": saved.get("model", ""),
        "ollama_base_url": saved.get("ollama_base_url", settings.ollama_base_url),
        "ollama_temperature": saved.get("ollama_temperature", 0.0),
        "ollama_num_ctx": saved.get("ollama_num_ctx", 8192),
        "ollama_max_output_tokens": saved.get("ollama_max_output_tokens", 8192),
        "ollama_embedding_model": saved.get("ollama_embedding_model", settings.ollama_embedding_model),
        "concept_inference_enabled": saved.get("concept_inference_enabled", True),
        "qwen3_thinking_enabled": saved.get("qwen3_thinking_enabled", True),
        "concept_inference_max_batches": saved.get("concept_inference_max_batches", 0),
    }
    digest = hashlib.sha256(
        json.dumps(relevant, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]
    from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
    return f"{SEMANTIC_MAP_VERSION}:{profile_version}:settings-{digest}"


def _semantic_map_version_current(index):
    """Avoid reusing semantic evidence produced by an older inference pipeline."""
    if not isinstance(index, dict):
        return False
    profile = index.get("profile") or {}
    profile_version = profile.get("method")
    if not isinstance(profile_version, str) or not profile_version:
        return False
    expected = _semantic_map_cache_version(profile_version)
    return index.get("semantic_map_version") == expected


def _deep_profile_queue_complete(profile):
    """A local index is reusable only when every eligible deep-profile unit is complete."""
    deep_profile = profile.get("deep_profile") if isinstance(profile, dict) else None
    if not isinstance(deep_profile, dict):
        return False
    try:
        return int(deep_profile.get("pending_table_count")) == 0
    except (TypeError, ValueError):
        return False


def _has_complete_change_tracking(snapshot):
    """Only trust a no-reprofile cache hit when SQL Server tracks every user table."""
    rows = ((snapshot or {}).get("catalog") or {}).get("change_tracking") or []
    if not rows or not isinstance(rows[0], dict):
        return False
    state = rows[0]
    try:
        tracked = int(state.get("tracked_table_count") or 0)
        total = int(state.get("user_table_count") or 0)
    except (TypeError, ValueError):
        return False
    return state.get("current_version") is not None and tracked == total


def _persist_database_index(source, snapshot_id, profile, semantic_map):
    from app.analysis.data_profiler import DataProfiler
    snapshot_record = store.get_snapshot_record(snapshot_id)
    if not snapshot_record:
        raise RuntimeError("Cannot index a missing database snapshot")
    profile_version = str(profile.get("method") or DataProfiler.VERSION)
    semantic_map_version = _semantic_map_cache_version(profile_version)
    store.save_database_index(
        source, snapshot_id, profile, semantic_map,
        _catalog_fingerprint(snapshot_record["snapshot"]),
        profile_version, semantic_map_version,
    )


def _cached_scan_response(source):
    """Return the last complete local index without touching SQL Server or Ollama.

    On upgrade, promote a complete legacy per-snapshot cache into the new
    database-scoped index so existing users do not need an expensive first rebuild.
    """
    index = store.get_database_index(source)
    if not index:
        legacy = store.latest_snapshot_record_for_source(source)
        if legacy:
            from app.analysis.data_profiler import DataProfiler
            legacy_profile = store.get_cached_analysis(
                legacy["id"], "table_profile", DataProfiler.VERSION
            )
            if legacy_profile is not None:
                legacy_semantic_version = _semantic_map_cache_version(
                    legacy_profile.get("method")
                )
                legacy_semantic_map = store.get_cached_analysis(
                    legacy["id"], "semantic_map", legacy_semantic_version
                )
                if legacy_semantic_map is None:
                    from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
                    previous_version = (
                        f"{SEMANTIC_MAP_VERSION}:{legacy_profile.get('method')}"
                    )
                    legacy_semantic_map = store.get_cached_analysis(
                        legacy["id"], "semantic_map", previous_version
                    )
                    if legacy_semantic_map is not None:
                        store.save_cached_analysis(
                            legacy["id"], "semantic_map",
                            legacy_semantic_version, legacy_semantic_map,
                        )
                if legacy_semantic_map is not None:
                    store.save_database_index(
                        source, legacy["id"], legacy_profile, legacy_semantic_map,
                        _catalog_fingerprint(legacy["snapshot"]),
                        str(legacy_profile.get("method") or DataProfiler.VERSION),
                        legacy_semantic_version,
                    )
                    index = store.get_database_index(source)
    if not index:
        return None
    record = store.get_snapshot_record(index["snapshot_id"])
    if not record:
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
        "data_shape_evidence": semantic_map.get("data_shape_evidence", {}),
        "data_relationship_evidence": semantic_map.get("data_relationship_evidence", {}),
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
            "data_shape_table_count": (semantic_map.get("data_shape_evidence") or {}).get("table_shape_count", 0),
            "data_shape_column_role_candidate_count": (semantic_map.get("data_shape_evidence") or {}).get("column_role_candidate_count", 0),
            "data_shape_table_role_candidate_count": (semantic_map.get("data_shape_evidence") or {}).get("table_role_candidate_count", 0),
            "data_quality_summary": (semantic_map.get("data_quality_evidence") or {}).get("summary", {}),
            "document_lifecycle_candidate_count": lifecycle.get("candidate_count", 0),
            "validated_document_transition_count": lifecycle.get("validated_transition_count", 0),
            "business_rule_candidate_count": 0,
            "live_view_validation_count": (snapshot.get("module_live_validation") or {}).get("validated_count", 0),
            "live_view_validation_failures": (snapshot.get("module_live_validation") or {}).get("failed_count", 0),
            "document_lifecycle_evidence": lifecycle,
        },
        "coverage": snapshot.get("coverage", {}),
        "catalog_summary": snapshot.get("catalog_summary", {}),
        "module_analysis_summary": (snapshot.get("module_analysis") or {}).get("summary", {}),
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


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    icon_path = STATIC_DIR / "favicon.ico"
    if not icon_path.is_file():
        raise HTTPException(status_code=404, detail="Favicon not found")
    return FileResponse(icon_path, media_type="image/x-icon")


def _restore_legacy_source_profile():
    """Restore the former single-connection settings into the new source registry."""
    saved = _saved()
    host = str(saved.get("host") or "").strip()
    database = str(saved.get("database") or "").strip()
    username = str(saved.get("username") or "").strip()
    if not (host and database and username):
        return

    try:
        port = int(saved.get("port") or 1433)
    except (TypeError, ValueError):
        logger.warning("Legacy SQL connection has an invalid port; it was not restored")
        return

    profiles = sources.list()
    restored = next(
        (
            item for item in profiles
            if item["host"].casefold() == host.casefold()
            and item["database"].casefold() == database.casefold()
            and item["username"].casefold() == username.casefold()
            and item["port"] == port
        ),
        None,
    )
    if restored is None:
        if profiles:
            return
        try:
            profile = {
                "display_name": str(saved.get("display_name") or f"{host}/{database}"),
                "host": host,
                "port": port,
                "database": database,
                "username": username,
                "driver": str(saved.get("driver") or "ODBC Driver 18 for SQL Server"),
                "encrypt": saved.get("encrypt", True),
                "trust_server_certificate": saved.get("trust_server_certificate", False),
            }
            restored = sources.add(profile, activate=True)
        except (TypeError, ValueError) as exc:
            logger.warning("Legacy SQL connection metadata could not be restored (%s)", type(exc).__name__)
            return

    # The old global keyring entry remains intact. Retry this copy on later reads
    # if the OS credential vault was temporarily unavailable during first startup.
    try:
        legacy_password = _password()
        if legacy_password and not source_credentials.get(restored["source_id"]):
            source_credentials.set(restored["source_id"], legacy_password)
    except Exception as exc:
        logger.warning("Legacy SQL credential could not be copied to the source vault (%s)",
                       type(exc).__name__)
    logger.info("Legacy SQL connection metadata is available in the source registry")


@app.get("/api/sources")
def list_sources():
    _restore_legacy_source_profile()
    return {"sources": sources.list(), "active_source": sources.get_active()}


@app.post("/api/sources", status_code=201)
def create_source(request: SourceRequest):
    profile = request.model_dump(exclude={"password"})
    try:
        created = sources.add(profile)
        try:
            source_credentials.set(created["source_id"], request.password)
        except CredentialStoreError as exc:
            sources.delete(created["source_id"])
            raise HTTPException(
                status_code=503,
                detail="ذخیره رمز این منبع در مخزن امن سیستم‌عامل ناموفق بود؛ منبع ثبت نشد.",
            ) from exc
        return {"source": created}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sources/{source_id}/activate")
def activate_source(source_id: str):
    try:
        active = sources.set_active(source_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="منبع موردنظر پیدا نشد.") from exc
    return {"active_source": active}


@app.delete("/api/sources/{source_id}")
def delete_source(source_id: str):
    if sources.get(source_id) is None:
        raise HTTPException(status_code=404, detail="منبع موردنظر پیدا نشد.")
    try:
        source_credentials.delete(source_id)
    except CredentialStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail="حذف رمز از مخزن امن سیستم‌عامل ناموفق بود؛ منبع حذف نشد.",
        ) from exc
    sources.delete(source_id)
    return {"deleted": True, "source_id": source_id}


@app.get("/api/settings")
def get_preferences():
    saved = _saved()
    defaults = {
        "ollama_base_url": settings.ollama_base_url,
        "ollama_timeout_seconds": settings.ollama_timeout_seconds,
        "ollama_temperature": 0.0,
        "ollama_num_ctx": 8192,
        "ollama_max_output_tokens": 8192,
        "ollama_embedding_model": settings.ollama_embedding_model,
        "concept_inference_enabled": True,
        "qwen3_thinking_enabled": True,
        "concept_inference_max_batches": 0,
        "sql_query_timeout_seconds": settings.sql_query_timeout_seconds,
        "sql_max_rows": settings.sql_max_rows,
    }
    return {**defaults, **saved, "password": "", "has_password": bool(_password())}


@app.put("/api/settings")
def save_preferences(request: PreferencesRequest):
    global ollama
    values = {
        "ollama_base_url": settings.ollama_base_url,
        "ollama_timeout_seconds": settings.ollama_timeout_seconds,
        **_saved(),
        **request.model_dump(exclude={"password"}, exclude_unset=True),
    }
    if request.password:
        vault = _vault()
        try:
            vault.set_password(CREDENTIAL_SERVICE, "sqlserver-password", request.password)
        except Exception as exc:
            raise HTTPException(status_code=503,
                detail=f"ذخیره رمز عبور در مخزن امن سیستم‌عامل ناموفق بود: {type(exc).__name__}") from exc
    preferences.save(values)
    ollama = _ollama_client_from_preferences(values)
    return {"saved": True, "has_password": bool(_password())}


@app.delete("/api/settings")
def delete_preferences():
    preferences.clear()
    try:
        _vault().delete_password(CREDENTIAL_SERVICE, "sqlserver-password")
    except (keyring.errors.PasswordDeleteError, HTTPException):
        pass
    return {"deleted": True}


@app.get("/api/health")
def health():
    global ollama
    saved = _saved()
    if saved.get("ollama_base_url"):
        ollama = _ollama_client_from_preferences(saved)
    status = ollama.health()
    hardware = detect_hardware()
    recommended = recommend_model(status.get("models", []),
        hardware.get("ram_available_gb"), hardware.get("gpu"))
    selected = saved.get("model")
    installed = {item.get("name") for item in status.get("models", [])
        if isinstance(item, dict)}
    return {"ollama": status, "hardware": hardware, "recommended_model": recommended,
        "selected_model": selected if selected in installed else recommended}


@app.post("/api/database/scan")
def scan_database(request: ConnectionRequest):
    source_identity = _database_identity(request)
    if request.force_rebuild:
        store.clear_analysis_checkpoints(source_identity)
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
            connection, snapshot, timeout=_sql_timeout(),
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
            connection, snapshot, source_identity, force_rebuild=request.force_rebuild,
        )
        from app.sqlserver.module_validation import validate_view_definitions
        scan_stage = "module_live_validation"
        _scan_progress({"stage": scan_stage, "status": "running"})
        _scan_progress({"stage": "module_live_validation", "status": "running"})
        snapshot["module_live_validation"] = validate_view_definitions(
            connection, snapshot, timeout=min(_sql_timeout(), 5)
        )
        from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
        scan_stage = "semantic_map_and_concept_inference"
        _scan_progress({"stage": scan_stage, "status": "running"})
        semantic_map, concept_validation = _build_semantic_map_with_inference(
            connection, profile, snapshot, progress_callback=_scan_progress,
            max_batches=_effective_inference_batches(request.max_inference_batches),
        )
        concept_evidence = semantic_map.get("business_concept_evidence") or {}
        lifecycle_evidence = semantic_map.get("document_lifecycle_evidence") or {
            "candidate_count": 0,
            "validated_transition_count": 0,
            "transitions": [],
            "raw_values_disclosed": False,
        }
        scan_stage = "snapshot_persistence"
        _scan_progress({
            "stage": scan_stage, "status": "running",
            "message": "ذخیره تصویر ساختار و پروفایل دیتابیس",
        })
        snapshot_id = store.save_snapshot(snapshot)

        scan_stage = "business_rule_discovery"
        _scan_progress({
            "stage": scan_stage, "status": "running",
            "message": "استخراج و ذخیره نامزدهای قواعد تجاری",
        })
        business_rule_candidate_count = _discover_and_persist_business_rule_candidates(
            snapshot["source"], snapshot, profile
        )

        scan_stage = "profile_cache_persistence"
        _scan_progress({
            "stage": scan_stage, "status": "running",
            "message": "ذخیره پروفایل جدول‌ها",
        })
        store.save_cached_analysis(
            snapshot_id, "table_profile", DataProfiler.VERSION, profile
        )

        semantic_map_version = _semantic_map_cache_version(profile.get("method"))
        scan_stage = "semantic_map_cache_persistence"
        _scan_progress({
            "stage": scan_stage, "status": "running",
            "message": "ذخیره نقشه معنایی و شواهد استنتاج",
        })
        store.save_cached_analysis(
            snapshot_id, "semantic_map", semantic_map_version, semantic_map
        )

        scan_stage = "database_index_persistence"
        _scan_progress({
            "stage": scan_stage, "status": "running",
            "message": "انتشار ایندکس نهایی دیتابیس",
        })
        _persist_database_index(snapshot["source"], snapshot_id, profile, semantic_map)

        scan_stage = "incremental_checkpoint_persistence"
        _scan_progress({
            "stage": scan_stage, "status": "running",
            "message": "ثبت نقطه بازیابی همگام‌سازی افزایشی",
        })
        _save_incremental_sync_checkpoint(snapshot["source"], snapshot)

        _scan_progress({
            "stage": "scan_finalizing", "status": "running",
            "message": "مراحل اسکن تکمیل شد؛ ثبت نتیجه نهایی",
        })
        return {"snapshot_id": snapshot_id, "source": snapshot["source"],
            "business_concept_evidence": _public_business_concept_evidence(concept_evidence),
        "data_shape_evidence": semantic_map.get("data_shape_evidence", {}),
        "data_relationship_evidence": semantic_map.get("data_relationship_evidence", {}),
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
                "data_shape_table_count": (semantic_map.get("data_shape_evidence") or {}).get("table_shape_count", 0),
                "data_shape_column_role_candidate_count": (semantic_map.get("data_shape_evidence") or {}).get("column_role_candidate_count", 0),
                "data_shape_table_role_candidate_count": (semantic_map.get("data_shape_evidence") or {}).get("table_role_candidate_count", 0),
                "data_quality_summary": (semantic_map.get("data_quality_evidence") or {}).get("summary", {}),
                "document_lifecycle_candidate_count": lifecycle_evidence.get("candidate_count", 0),
                "validated_document_transition_count": lifecycle_evidence.get("validated_transition_count", 0),
                "business_rule_candidate_count": business_rule_candidate_count,
                "live_view_validation_count": snapshot["module_live_validation"]["validated_count"],
                "live_view_validation_failures": snapshot["module_live_validation"]["failed_count"],
                "document_lifecycle_evidence": lifecycle_evidence,
            },
            "coverage": snapshot["coverage"],
            "catalog_summary": snapshot.get("catalog_summary", {}),
        "module_analysis_summary": (snapshot.get("module_analysis") or {}).get("summary", {}),
            "constraint_validation": snapshot.get("constraint_validation", {}),
            "catalog_counts": {key: len(value) for key, value in snapshot["catalog"].items()},
            "unavailable": snapshot.get("unavailable", [])}
    except (SqlServerError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Database scan failed at stage=%s", scan_stage)
        raise HTTPException(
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


@app.post("/api/database/scan-jobs")
def start_database_scan_job(request: ConnectionRequest):
    return _start_scan_job(lambda: scan_database(request))


@app.post("/api/sources/{source_id}/scan-jobs")
def start_registered_source_scan_job(
    source_id: str, force_rebuild: bool = False,
    max_inference_batches: int | None = None,
):
    return _start_scan_job(lambda: scan_registered_source(
        source_id, force_rebuild=force_rebuild,
        max_inference_batches=_effective_inference_batches(max_inference_batches),
    ))


def _registered_source_credentials(source_id):
    profile = sources.get(source_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="منبع موردنظر پیدا نشد.")
    try:
        password = source_credentials.get(source_id)
    except CredentialStoreError as exc:
        raise HTTPException(status_code=503, detail="دسترسی به رمز منبع در مخزن امن سیستم‌عامل ناموفق بود.") from exc
    if not password:
        raise HTTPException(status_code=409, detail="رمز این منبع در مخزن امن سیستم‌عامل موجود نیست؛ منبع را دوباره با رمز ثبت کنید.")
    credentials = SqlServerCredentials(
        host=profile["host"], port=profile["port"], database=profile["database"],
        username=profile["username"], password=password, driver=profile["driver"],
        encrypt=profile["encrypt"],
        trust_server_certificate=profile["trust_server_certificate"],
    )
    return profile, credentials


@app.post("/api/sources/{source_id}/scan")
def scan_registered_source(
    source_id: str, force_rebuild: bool = False,
    max_inference_batches: int | None = None,
):
    source_profile = sources.get(source_id)
    if source_profile is None:
        raise HTTPException(status_code=404, detail="منبع موردنظر پیدا نشد.")
    source_identity = _database_identity(source_profile)
    if force_rebuild:
        store.clear_analysis_checkpoints(source_identity)
    profile, credentials = _registered_source_credentials(source_id)
    connection = None
    try:
        connection = connect(credentials)
        _scan_progress({"stage": "catalog_inspection", "status": "running"})
        snapshot = inspect_database(connection)
        _scan_progress({"stage": "constraint_validation", "status": "running"})
        snapshot["constraint_validation"] = validate_database_constraints(
            connection, snapshot, timeout=_sql_timeout(),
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
            connection, snapshot, source_identity, force_rebuild=force_rebuild,
        )
        from app.sqlserver.module_validation import validate_view_definitions
        _scan_progress({"stage": "module_live_validation", "status": "running"})
        snapshot["module_live_validation"] = validate_view_definitions(
            connection, snapshot, timeout=min(_sql_timeout(), 5)
        )
        _scan_progress({"stage": "semantic_map_and_concept_inference", "status": "running"})
        semantic_map, concept_validation = _build_semantic_map_with_inference(
            connection, profile_data, snapshot, progress_callback=_scan_progress,
            max_batches=max_inference_batches,
        )
        from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
        concept_evidence = semantic_map.get("business_concept_evidence") or {}
        lifecycle_evidence = semantic_map.get("document_lifecycle_evidence") or {
            "candidate_count": 0,
            "validated_transition_count": 0,
            "transitions": [],
            "raw_values_disclosed": False,
        }
        _scan_progress({"stage": "snapshot_persistence", "status": "running", "message": "ذخیره تصویر ساختار و پروفایل دیتابیس"})
        snapshot_id = store.save_snapshot(snapshot)
        _scan_progress({"stage": "business_rule_discovery", "status": "running", "message": "استخراج و ذخیره نامزدهای قواعد تجاری"})
        business_rule_candidate_count = _discover_and_persist_business_rule_candidates(
            snapshot["source"], snapshot, profile_data
        )
        _scan_progress({"stage": "profile_cache_persistence", "status": "running", "message": "ذخیره پروفایل جدول‌ها"})
        store.save_cached_analysis(
            snapshot_id, "table_profile", DataProfiler.VERSION, profile_data
        )
        semantic_map_version = _semantic_map_cache_version(profile_data.get("method"))
        _scan_progress({"stage": "semantic_map_cache_persistence", "status": "running", "message": "ذخیره نقشه معنایی و شواهد استنتاج"})
        store.save_cached_analysis(
            snapshot_id, "semantic_map", semantic_map_version, semantic_map
        )
        _scan_progress({"stage": "database_index_persistence", "status": "running", "message": "انتشار ایندکس نهایی دیتابیس"})
        _persist_database_index(snapshot["source"], snapshot_id, profile_data, semantic_map)
        _scan_progress({"stage": "incremental_checkpoint_persistence", "status": "running", "message": "ثبت نقطه بازیابی همگام‌سازی افزایشی"})
        _save_incremental_sync_checkpoint(snapshot["source"], snapshot)
        _scan_progress({"stage": "scan_finalizing", "status": "running", "message": "مراحل اسکن تکمیل شد؛ ثبت نتیجه نهایی"})
        return {
            "snapshot_id": snapshot_id,
            "source": snapshot["source"],
            "business_concept_evidence": _public_business_concept_evidence(concept_evidence),
        "data_shape_evidence": semantic_map.get("data_shape_evidence", {}),
        "data_relationship_evidence": semantic_map.get("data_relationship_evidence", {}),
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
                "raw_values_disclosed": profile_data["raw_values_disclosed"],
                "semantic_map_version": semantic_map_version,
                "business_concept_hypothesis_count": semantic_map["business_concept_hypothesis_count"],
                "business_concept_inference_status": concept_evidence.get("inference_status", "unavailable"),
                "business_concept_validation_status": concept_evidence.get("validation_status", "not_required"),
                "business_concept_validation_candidate_count": concept_validation.get("candidate_count", 0),
                "business_concept_candidate_table_count": concept_evidence.get("candidate_table_count", 0),
                "business_concept_attempted_batch_count": concept_evidence.get("attempted_batch_count", 0),
                "business_concept_successful_batch_count": concept_evidence.get("successful_batch_count", 0),
                "processed_table_count": profile_data.get("processed_table_count", 0),
                "budget_exhausted": profile_data.get("budget_exhausted", False),
                "structural_hypothesis_count": semantic_map["structural_hypothesis_count"],
                "data_shape_hypothesis_count": semantic_map["data_shape_hypothesis_count"],
                "data_shape_table_count": (semantic_map.get("data_shape_evidence") or {}).get("table_shape_count", 0),
                "data_shape_column_role_candidate_count": (semantic_map.get("data_shape_evidence") or {}).get("column_role_candidate_count", 0),
                "data_shape_table_role_candidate_count": (semantic_map.get("data_shape_evidence") or {}).get("table_role_candidate_count", 0),
                "data_quality_summary": (semantic_map.get("data_quality_evidence") or {}).get("summary", {}),
                "document_lifecycle_candidate_count": lifecycle_evidence.get("candidate_count", 0),
                "validated_document_transition_count": lifecycle_evidence.get("validated_transition_count", 0),
                "business_rule_candidate_count": business_rule_candidate_count,
                "live_view_validation_count": snapshot["module_live_validation"]["validated_count"],
                "live_view_validation_failures": snapshot["module_live_validation"]["failed_count"],
                "document_lifecycle_evidence": lifecycle_evidence,
            },
            "coverage": snapshot["coverage"],
            "catalog_summary": snapshot.get("catalog_summary", {}),
        "module_analysis_summary": (snapshot.get("module_analysis") or {}).get("summary", {}),
            "constraint_validation": snapshot.get("constraint_validation", {}),
            "catalog_counts": {key: len(value) for key, value in snapshot["catalog"].items()},
            "unavailable": snapshot.get("unavailable", []),
        }
    except (SqlServerError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if connection is not None:
            connection.close()


@app.post("/api/sources/{source_id}/ask")
def ask_registered_source(source_id: str, request: SourceAskRequest):
    profile, credentials = _registered_source_credentials(source_id)
    identity = _database_identity(profile)
    snapshot_record = store.latest_snapshot_record_for_source(identity)
    if snapshot_record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین منبع را اسکن کنید.")
    installed = ollama.health()
    names = {item.get("name") for item in installed.get("models", []) if isinstance(item, dict)}
    if not installed.get("available") or request.model not in names:
        raise HTTPException(status_code=400, detail="مدل انتخاب‌شده در Ollama نصب یا در دسترس نیست.")
    connection = None
    try:
        assistant = DatabaseAssistant(
            ollama, request.model,
            max_rows=_saved().get("sql_max_rows", settings.sql_max_rows),
            timeout=_saved().get("sql_query_timeout_seconds", settings.sql_query_timeout_seconds),
            knowledge_store=store, snapshot_id=snapshot_record["id"],
            embedding_model=_saved().get("ollama_embedding_model", settings.ollama_embedding_model),
        )
        connection = connect(credentials)
        return assistant.answer(connection, request.question, snapshot_record["snapshot"])
    except (SqlServerError, AssistantError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected error while answering registered SQL Server source")
        raise HTTPException(
            status_code=500,
            detail=f"خطای داخلی هنگام تحلیل دیتابیس ({type(exc).__name__}).",
        ) from exc
    finally:
        if connection is not None:
            connection.close()


@app.post("/api/reports/multi-source")
def multi_source_report(request: MultiSourceReportRequest):
    if len(set(request.source_ids)) != len(request.source_ids):
        raise HTTPException(status_code=400, detail="شناسه منبع تکراری است.")

    installed = ollama.health()
    names = {
        item.get("name") for item in installed.get("models", [])
        if isinstance(item, dict)
    }
    if not installed.get("available") or request.model not in names:
        raise HTTPException(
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
                embedding_model=_saved().get("ollama_embedding_model", settings.ollama_embedding_model),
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
        except HTTPException as exc:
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


@app.get("/api/sources/{source_id}/knowledge")
def registered_source_knowledge(source_id: str):
    profile = sources.get(source_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="منبع موردنظر پیدا نشد.")
    identity = _database_identity(profile)
    record = store.latest_snapshot_record_for_source(identity)
    if record is None:
        raise HTTPException(status_code=404, detail="هنوز ساختاری برای این منبع اسکن نشده است.")

    snapshot = record["snapshot"]
    profile_data = store.get_cached_analysis(
        record["id"], "table_profile", DataProfiler.VERSION
    )
    profile_summary = None
    business_concept_evidence = None
    if profile_data is not None:
        from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
        semantic_map_version = _semantic_map_cache_version(profile_data.get("method"))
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
            "business_concept_candidate_table_count": (
                semantic_map.get("business_concept_evidence") or {}
            ).get("candidate_table_count", 0),
            "business_concept_attempted_batch_count": (
                semantic_map.get("business_concept_evidence") or {}
            ).get("attempted_batch_count", 0),
            "business_concept_successful_batch_count": (
                semantic_map.get("business_concept_evidence") or {}
            ).get("successful_batch_count", 0),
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
            "data_shape_table_count": (semantic_map.get("data_shape_evidence") or {}).get("table_shape_count", 0),
            "data_shape_column_role_candidate_count": (semantic_map.get("data_shape_evidence") or {}).get("column_role_candidate_count", 0),
            "data_shape_table_role_candidate_count": (semantic_map.get("data_shape_evidence") or {}).get("table_role_candidate_count", 0),
            "data_quality_summary": (semantic_map.get("data_quality_evidence") or {}).get("summary", {}),
            "document_lifecycle_candidate_count": semantic_map.get("document_lifecycle_evidence", {}).get("candidate_count", 0),
            "validated_document_transition_count": semantic_map.get("document_lifecycle_evidence", {}).get("validated_transition_count", 0),
            "document_lifecycle_evidence": semantic_map.get("document_lifecycle_evidence", {}),
        }
    return {
        **snapshot,
        "snapshot_id": record["id"],
        "profile_summary": profile_summary,
        "business_concept_evidence": business_concept_evidence,
        "data_shape_evidence": (semantic_map.get("data_shape_evidence") or {}),
        "data_relationship_evidence": (semantic_map.get("data_relationship_evidence") or {}),
    }


@app.get("/api/database/knowledge")
def database_knowledge():
    snapshot = store.latest_snapshot()
    if snapshot is None:
        raise HTTPException(status_code=404, detail="No database metadata snapshot exists")
    return snapshot


@app.get("/api/database/profile")
def database_profile():
    record = store.latest_snapshot_record()
    if record is None:
        raise HTTPException(status_code=404, detail="No database metadata snapshot exists")
    profile = store.get_cached_analysis(
        record["id"], "table_profile", DataProfiler.VERSION
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="No data profile exists for the latest scan")
    from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
    semantic_map_version = _semantic_map_cache_version(profile.get("method"))
    semantic_map = store.get_cached_analysis(
        record["id"], "semantic_map", semantic_map_version
    ) or {}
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
            "business_concept_candidate_table_count": (
                semantic_map.get("business_concept_evidence") or {}
            ).get("candidate_table_count", 0),
            "business_concept_attempted_batch_count": (
                semantic_map.get("business_concept_evidence") or {}
            ).get("attempted_batch_count", 0),
            "business_concept_successful_batch_count": (
                semantic_map.get("business_concept_evidence") or {}
            ).get("successful_batch_count", 0),
            "structural_hypothesis_count": semantic_map.get(
                "structural_hypothesis_count", 0
            ),
            "data_shape_hypothesis_count": semantic_map.get(
                "data_shape_hypothesis_count", 0
            ),
            "data_shape_table_count": (
                semantic_map.get("data_shape_evidence") or {}
            ).get("table_shape_count", 0),
            "data_shape_column_role_candidate_count": (
                semantic_map.get("data_shape_evidence") or {}
            ).get("column_role_candidate_count", 0),
            "data_shape_table_role_candidate_count": (
                semantic_map.get("data_shape_evidence") or {}
            ).get("table_role_candidate_count", 0),
            "data_quality_summary": (semantic_map.get("data_quality_evidence") or {}).get("summary", {}),
            "document_lifecycle_candidate_count": semantic_map.get("document_lifecycle_evidence", {}).get("candidate_count", 0),
            "validated_document_transition_count": semantic_map.get("document_lifecycle_evidence", {}).get("validated_transition_count", 0),
            "document_lifecycle_evidence": semantic_map.get("document_lifecycle_evidence", {}),
        },
    }


@app.post("/api/database/business-rules/validate")
def validate_business_rule(request: BusinessRuleValidationRequest):
    """Validate a declarative rule against the exact table in the latest database snapshot."""
    source = _database_identity(request)
    record = store.latest_snapshot_record_for_source(source)
    if record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
    from app.analysis.business_rule_dsl import BusinessRuleDslError
    from app.analysis.formula_registry import formula_fingerprint
    try:
        validated = _validate_business_rule_definition(record["snapshot"], request.definition)
    except (BusinessRuleDslError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "valid": True, "validated_definition": validated,
        "schema_fingerprint": formula_fingerprint(record["snapshot"]),
        "snapshot_id": record["id"], "execution_ready": False,
        "status": "validation_only",
    }


@app.post("/api/database/business-rules/candidates", status_code=201)
def create_business_rule_candidate(request: BusinessRuleCandidateRequest):
    """Store a validated hypothesis; candidates are never executable before approval."""
    source = _database_identity(request)
    record = store.latest_snapshot_record_for_source(source)
    if record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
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
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "saved": True, "candidate_id": candidate_id, "status": "candidate",
        "execution_ready": False, "schema_fingerprint": fingerprint,
        "snapshot_id": record["id"],
    }


@app.get("/api/database/business-rules/candidates")
def list_business_rule_candidates(host: str, database: str, port: int = 1433):
    source = {"host": host, "port": port, "database": database}
    record = store.latest_snapshot_record_for_source(source)
    if record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
    from app.analysis.formula_registry import formula_fingerprint
    fingerprint = formula_fingerprint(record["snapshot"])
    current = store.get_business_rule_candidates(source, fingerprint)
    stale = store.get_business_rule_candidates(source, statuses=("stale",))
    return {
        "candidates": current + stale,
        "schema_fingerprint": fingerprint, "snapshot_id": record["id"],
    }


@app.post("/api/database/business-rules/candidates/{candidate_id}/approve")
def approve_business_rule_candidate(candidate_id: int, request: BusinessRuleApprovalRequest):
    source = _database_identity(request)
    record = store.latest_snapshot_record_for_source(source)
    if record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
    from app.analysis.business_rule_dsl import BusinessRuleDslError
    from app.analysis.formula_registry import formula_fingerprint
    fingerprint = formula_fingerprint(record["snapshot"])
    candidates = store.get_business_rule_candidates(source, statuses=("candidate",))
    candidate = next((item for item in candidates if item["id"] == candidate_id), None)
    if candidate is None:
        raise HTTPException(status_code=404, detail="business_rule_candidate_not_found")
    if candidate["schema_fingerprint"] != fingerprint:
        store.set_business_rule_candidate_status(
            source, candidate_id, candidate["schema_fingerprint"], "stale"
        )
        raise HTTPException(status_code=409, detail="business_rule_candidate_schema_changed")
    try:
        _validate_business_rule_definition(record["snapshot"], candidate["definition"])
    except (BusinessRuleDslError, ValueError) as exc:
        store.set_business_rule_candidate_status(
            source, candidate_id, fingerprint, "stale"
        )
        raise HTTPException(status_code=409, detail="business_rule_candidate_requires_revalidation") from exc
    if not store.set_business_rule_candidate_status(
        source, candidate_id, fingerprint, "approved", request.approved_by
    ):
        raise HTTPException(status_code=409, detail="business_rule_candidate_state_changed")
    return {
        "approved": True, "candidate_id": candidate_id,
        "status": "approved", "execution_ready": False,
    }


@app.get("/api/database/business-formulas")
def get_business_formulas(host: str, database: str, port: int = 1433):
    source = {"host": host, "port": port, "database": database}
    record = store.latest_snapshot_record_for_source(source)
    if record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
    from app.analysis.formula_registry import formula_fingerprint
    fingerprint = formula_fingerprint(record["snapshot"])
    return {
        "formulas": store.get_business_formulas(source, fingerprint),
        "schema_fingerprint": fingerprint,
        "snapshot_id": record["id"],
    }


@app.post("/api/database/business-formulas", status_code=201)
def save_business_formula(request: BusinessFormulaRequest):
    source = _database_identity(request)
    record = store.latest_snapshot_record_for_source(source)
    if record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
    snapshot = record["snapshot"]
    catalog = snapshot.get("catalog", {})
    schema_key, table_key = request.schema_name.casefold(), request.table_name.casefold()
    table_exists = any(
        str(item.get("schema_name") or "").casefold() == schema_key
        and str(item.get("name") or item.get("table_name") or "").casefold() == table_key
        for item in catalog.get("objects", []) + catalog.get("table_details", [])
    )
    if not table_exists:
        raise HTTPException(status_code=422, detail="جدول در snapshot فعلی دیتابیس پیدا نشد.")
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
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/database/semantic-memory")
def get_semantic_memory(host: str, database: str, port: int = 1433):
    try:
        return {"corrections": store.get_semantic_corrections({
            "host": host, "port": port, "database": database,
        })}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/database/semantic-memory")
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
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/database/concept-inference")
def run_limited_concept_inference(request: ConceptInferenceRequest):
    """Run bounded inference against an already persisted profile, without rescanning SQL."""
    snapshot_record = store.latest_snapshot_record_for_source(_database_identity(request))
    if snapshot_record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
    profile = store.get_cached_analysis(
        snapshot_record["id"], "table_profile", DataProfiler.VERSION
    )
    if not isinstance(profile, dict) or not profile.get("tables"):
        raise HTTPException(
            status_code=409,
            detail="پروفایل ذخیره‌شده برای این دیتابیس موجود نیست؛ ابتدا اسکن کامل پروفایل را اجرا کنید.",
        )
    connection = None
    try:
        connection = connect(_credentials(request))
        semantic_map, validation = _build_semantic_map_with_inference(
            connection, profile, snapshot_record["snapshot"],
            progress_callback=_scan_progress,
            max_batches=_effective_inference_batches(request.max_inference_batches),
        )
        evidence = semantic_map.get("business_concept_evidence") or {}
        if evidence.get("status") in {"completed", "partial"}:
            from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
            semantic_map_version = (
                _semantic_map_cache_version(profile.get("method"))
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
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Bounded concept inference failed")
        raise HTTPException(
            status_code=500,
            detail={
                "code": "concept_inference_failed",
                "error_type": type(exc).__name__,
            },
        ) from exc
    finally:
        if connection is not None:
            connection.close()


@app.post("/api/assistant/ask")
def ask_database(request: AskRequest):
    snapshot_record = store.latest_snapshot_record_for_source(_database_identity(request))
    if snapshot_record is None:
        raise HTTPException(status_code=409, detail="ابتدا همین دیتابیس را اسکن کنید.")
    snapshot_id = snapshot_record["id"]
    snapshot = snapshot_record["snapshot"]
    installed = ollama.health()
    names = {item.get("name") for item in installed.get("models", []) if isinstance(item, dict)}
    if not installed.get("available") or request.model not in names:
        raise HTTPException(status_code=400, detail="مدل انتخاب‌شده در Ollama نصب یا در دسترس نیست.")
    connection = None
    try:
        assistant = DatabaseAssistant(ollama, request.model,
            max_rows=_saved().get("sql_max_rows", settings.sql_max_rows),
            timeout=_saved().get("sql_query_timeout_seconds", settings.sql_query_timeout_seconds),
            knowledge_store=store, snapshot_id=snapshot_id,
            embedding_model=_saved().get("ollama_embedding_model", settings.ollama_embedding_model))
        # Semantic discovery always performs live read-only SQL validation, even
        # when its profiling snapshot and model analysis are cached.
        connection = connect(_credentials(request))
        return assistant.answer(connection, request.question, snapshot)
    except (SqlServerError, AssistantError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected error while answering database question")
        raise HTTPException(
            status_code=500,
            detail=f"خطای داخلی هنگام تحلیل دیتابیس ({type(exc).__name__}). جزئیات کامل در گزارش اجرای سرور ثبت شد.",
        ) from exc
    finally:
        if connection is not None:
            connection.close()
