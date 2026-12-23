"""HTTP adapters for database scanning, reporting and semantic operations.

Business logic remains in application services; this module owns only HTTP routing.
"""
from fastapi import APIRouter, Request

from app.contracts.requests import (
    BusinessFormulaRequest, BusinessRuleApprovalRequest,
    BusinessRuleCandidateRequest, BusinessRuleValidationRequest,
    ConceptInferenceRequest, ConnectionRequest, MultiSourceReportRequest,
    SemanticCorrectionRequest,
)

router = APIRouter(tags=["database"])


def _call(request: Request, name: str, *args, **kwargs):
    return request.app.state.handlers[name](*args, **kwargs)


@router.post("/api/database/scan")
def scan_database(payload: ConnectionRequest, request: Request):
    return _call(request, "scan_database", payload)


@router.post("/api/sources/{source_id}/scan")
def scan_registered_source(
    source_id: str, request: Request, force_rebuild: bool = False,
    max_inference_batches: int | None = None,
):
    return _call(
        request, "scan_registered_source", source_id,
        force_rebuild=force_rebuild, max_inference_batches=max_inference_batches,
    )


@router.post("/api/reports/multi-source")
def multi_source_report(payload: MultiSourceReportRequest, request: Request):
    return _call(request, "multi_source_report", payload)


@router.get("/api/sources/{source_id}/knowledge")
def registered_source_knowledge(source_id: str, request: Request):
    return _call(request, "registered_source_knowledge", source_id)


@router.get("/api/database/knowledge")
def database_knowledge(request: Request):
    return _call(request, "database_knowledge")


@router.get("/api/database/profile")
def database_profile(request: Request):
    return _call(request, "database_profile")


@router.post("/api/database/business-rules/validate")
def validate_business_rule(payload: BusinessRuleValidationRequest, request: Request):
    return _call(request, "validate_business_rule", payload)


@router.post("/api/database/business-rules/candidates", status_code=201)
def create_business_rule_candidate(payload: BusinessRuleCandidateRequest, request: Request):
    return _call(request, "create_business_rule_candidate", payload)


@router.get("/api/database/business-rules/candidates")
def list_business_rule_candidates(host: str, database: str, request: Request, port: int = 1433):
    return _call(request, "list_business_rule_candidates", host, database, port)


@router.post("/api/database/business-rules/candidates/{candidate_id}/approve")
def approve_business_rule_candidate(candidate_id: int, payload: BusinessRuleApprovalRequest, request: Request):
    return _call(request, "approve_business_rule_candidate", candidate_id, payload)


@router.get("/api/database/business-formulas")
def get_business_formulas(host: str, database: str, request: Request, port: int = 1433):
    return _call(request, "get_business_formulas", host, database, port)


@router.post("/api/database/business-formulas", status_code=201)
def save_business_formula(payload: BusinessFormulaRequest, request: Request):
    return _call(request, "save_business_formula", payload)


@router.get("/api/database/semantic-memory")
def get_semantic_memory(host: str, database: str, request: Request, port: int = 1433):
    return _call(request, "get_semantic_memory", host, database, port)


@router.post("/api/database/semantic-memory")
def save_semantic_memory(payload: SemanticCorrectionRequest, request: Request):
    return _call(request, "save_semantic_memory", payload)


@router.post("/api/database/concept-inference")
def run_limited_concept_inference(payload: ConceptInferenceRequest, request: Request):
    return _call(request, "run_limited_concept_inference", payload)
