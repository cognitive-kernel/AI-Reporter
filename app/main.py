import hmac
import logging
import sys
from contextlib import asynccontextmanager
import time
import threading
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from app.contracts.requests import (
    AskRequest, BusinessFormulaRequest, BusinessRuleApprovalRequest,
    BusinessRuleCandidateRequest, BusinessRuleValidationRequest,
    ConceptInferenceRequest, ConnectionRequest, MultiSourceReportRequest,
    SemanticCorrectionRequest, SourceAskRequest,
)

from app.config import get_settings
from app.contracts import ApiError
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
from app.observability import observe_request
from app.llm import LLMProviderRegistry
from app.llm.factory import build_ollama_provider
from app.services.assistant import AssistantError, DatabaseAssistant
from app.services.errors import DomainError
from app.services.scan_jobs import ScanJobService
from app.worker_supervisor import start_scan_worker_monitor
from app.services.database_runtime import build_database_handlers
from app.services.scan_support import (
    catalog_fingerprint, database_identity, deep_profile_queue_complete,
    has_complete_change_tracking, public_business_concept_evidence,
    semantic_map_version_current, validate_business_rule_definition,
)
from app.routes.sources import router as sources_router
from app.routes.assistant import router as assistant_router
from app.routes.scan_jobs import router as scan_jobs_router
from app.routes.settings import router as settings_router
from app.routes.ui import router as ui_router
from app.routes.health import router as health_router
from app.routes.scan import router as scan_router
from app.routes.domain import router as domain_router
from app.settings_store import SettingsStore
from app.sqlserver import SqlServerCredentials, SqlServerError, connect, inspect_database

# Backward-compatible aliases; new application code imports the public names above.
_catalog_fingerprint = catalog_fingerprint
_database_identity = database_identity
_deep_profile_queue_complete = deep_profile_queue_complete
_has_complete_change_tracking = has_complete_change_tracking
_public_business_concept_evidence = public_business_concept_evidence
_semantic_map_version_current = semantic_map_version_current
_validate_business_rule_definition = validate_business_rule_definition

__all__ = [
    "app",
    "settings",
    "logger",
    "CredentialStore",
    "CredentialStoreError",
    "SourceRegistry",
    "DataProfiler",
    "deep_profile_table_key",
    "aggregate_confirmed_source_results",
    "describe_aggregate_output_candidates",
    "reconcile_source_semantics",
    "validate_database_constraints",
    "detect_hardware",
    "recommend_model",
    "KnowledgeStore",
    "observe_request",
    "LLMProviderRegistry",
    "build_ollama_provider",
    "AssistantError",
    "DatabaseAssistant",
    "ScanJobService",
    "catalog_fingerprint",
    "database_identity",
    "deep_profile_queue_complete",
    "has_complete_change_tracking",
    "public_business_concept_evidence",
    "semantic_map_version_current",
    "validate_business_rule_definition",
    "ConnectionRequest",
    "AskRequest",
    "SourceAskRequest",
    "BusinessFormulaRequest",
    "BusinessRuleApprovalRequest",
    "BusinessRuleCandidateRequest",
    "BusinessRuleValidationRequest",
    "ConceptInferenceRequest",
    "MultiSourceReportRequest",
    "SemanticCorrectionRequest",
    "SqlServerCredentials",
    "SqlServerError",
    "connect",
    "inspect_database",
]

logger = logging.getLogger("ai_reporter")
settings = get_settings()


@asynccontextmanager
async def lifespan(application):
    start_scan_worker_monitor()
    yield
    service = getattr(application.state, "scan_jobs", None)
    if service is not None:
        service.shutdown(wait=True)


app = FastAPI(title="AI-Reporter", version="0.3.0", lifespan=lifespan)


@app.exception_handler(HTTPException)
async def api_http_error(request, exc):
    payload = ApiError(
        detail=exc.detail,
        request_id=getattr(request.state, "request_id", None),
    ).model_dump(exclude_none=True)
    return JSONResponse(
        status_code=exc.status_code,
        content=payload,
        headers=exc.headers,
    )


@app.exception_handler(DomainError)
async def api_domain_error(request, exc):
    payload = ApiError(
        detail=exc.detail,
        error_type=type(exc).__name__,
        request_id=getattr(request.state, "request_id", None),
    ).model_dump(exclude_none=True)
    return JSONResponse(
        status_code=exc.status_code,
        content=payload,
        headers=exc.headers,
    )


STATIC_DIR = Path(__file__).parent / "static"

_api_rate_lock = threading.Lock()
_api_rate_windows = {}


def _is_loopback_bind(host):
    normalized = str(host or "").strip().strip("[]").casefold()
    if normalized == "localhost":
        return True
    try:
        from ipaddress import ip_address
        return ip_address(normalized).is_loopback
    except ValueError:
        return False


@app.middleware("http")
async def protect_api(request, call_next):
    if (
        settings.app_require_https
        and request.url.scheme.casefold() != "https"
        and request.url.path not in {"/health/live", "/health/ready"}
    ):
        return JSONResponse(
            status_code=403,
            content={
                "detail": "HTTPS is required for this service.",
                "request_id": getattr(request.state, "request_id", None),
            },
        )
    if not request.url.path.startswith("/api/"):
        return await call_next(request)

    client_host = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with _api_rate_lock:
        previous = _api_rate_windows.get(client_host, [])
        recent = [stamp for stamp in previous if now - stamp < 60.0]
        if len(recent) >= settings.app_rate_limit_per_minute:
            _api_rate_windows[client_host] = recent
            return JSONResponse(status_code=429,
                content={
                    "detail": "درخواست‌های API بیش از حد مجاز است؛ کمی بعد دوباره تلاش کنید.",
                    "request_id": getattr(request.state, "request_id", None),
                },
                headers={"Retry-After": "60"})
        recent.append(now)
        _api_rate_windows[client_host] = recent
        if len(_api_rate_windows) > 2048:
            stale_before = now - 60.0
            for key in [key for key, values in _api_rate_windows.items()
                        if not values or values[-1] < stale_before]:
                _api_rate_windows.pop(key, None)

    if settings.app_auth_required or settings.app_require_https or not _is_loopback_bind(settings.app_host):
        supplied = request.headers.get("authorization", "")
        scheme, _, token = supplied.partition(" ")
        if scheme.casefold() != "bearer" or not hmac.compare_digest(
            token.strip(), settings.app_api_token
        ):
            return JSONResponse(status_code=401,
                content={
                    "detail": "توکن معتبر API الزامی است.",
                    "request_id": getattr(request.state, "request_id", None),
                },
                headers={"WWW-Authenticate": "Bearer"})
    return await call_next(request)


@app.middleware("http")
async def observe_http_requests(request, call_next):
    request_id = request.headers.get("x-request-id", "").strip()
    if not request_id or len(request_id) > 128 or any(ord(char) < 33 for char in request_id):
        request_id = uuid.uuid4().hex
    request.state.request_id = request_id
    started = time.monotonic()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        elapsed_ms = (time.monotonic() - started) * 1000
        observe_request(request.method, status_code, elapsed_ms)
        logger.info("http_request", extra={"request_id": request_id,
                    "http_method": request.method, "http_status": status_code,
                    "duration_ms": round(elapsed_ms, 2)})


ollama = build_ollama_provider(
    settings.ollama_base_url,
    settings.ollama_fallback_base_url,
    settings.ollama_timeout_seconds,
    settings.ollama_num_ctx,
    settings.llm_retry_attempts,
)
store = KnowledgeStore(settings.knowledge_db_path)
scan_jobs = ScanJobService(
    settings.knowledge_db_path.with_name("scan_jobs.sqlite3"),
    timeout_seconds=settings.scan_job_timeout_seconds,
    legacy_path=settings.knowledge_db_path,
)
preferences = SettingsStore(settings.knowledge_db_path)
sources = SourceRegistry(settings.knowledge_db_path)
source_credentials = CredentialStore(
    master_key=settings.app_credentials_master_key,
    vault_path=settings.credential_vault_path,
)
default_credentials = CredentialStore(
    service_prefix="AI-Reporter", account_name="password",
    fallback_account_names=("sqlserver-password",),
    master_key=settings.app_credentials_master_key,
    vault_path=settings.credential_vault_path,
)
app.state.sources = sources
app.state.source_credentials = source_credentials
app.state.preferences = preferences
app.state.default_credentials = default_credentials
app.state.static_dir = STATIC_DIR
app.state.ollama = ollama
app.state.settings = settings
app.state.llm_providers = LLMProviderRegistry()
app.state.llm_providers.register("ollama", ollama)
app.state.scan_jobs = scan_jobs
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(sources_router)
app.include_router(scan_jobs_router)
app.include_router(settings_router)
app.include_router(ui_router)
app.include_router(health_router)
app.include_router(scan_router)
app.include_router(domain_router)
app.include_router(assistant_router)

# Scan job state is persisted in the local knowledge database.


handlers, runtime_helpers = build_database_handlers(sys.modules[__name__])
for _handler_name, _handler in {**handlers, **runtime_helpers}.items():
    globals()[_handler_name] = _handler
app.state.scan_database = handlers["scan_database"]
app.state.scan_registered_source = handlers["scan_registered_source"]
app.state.handlers = handlers
app.state.update_ollama = runtime_helpers["_replace_ollama"]
