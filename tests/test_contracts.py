import pytest
from pydantic import ValidationError

from app.contracts import ContractError, Evidence, ModuleRequest, ModuleResult, validate_request
from app.contracts.requests import AskRequest, ConnectionRequest


def test_module_contracts_are_versioned_and_reject_unknown_fields():
    request = ModuleRequest(request_id="r-1", operation="scan", payload={})
    assert request.contract_version == "1.0"
    with pytest.raises(ContractError):
        validate_request({
            "request_id": "r-1", "operation": "scan", "unexpected": True,
        })


def test_evidence_requires_timezone_and_explicit_status():
    with pytest.raises(ValidationError):
        Evidence(source="catalog", statement="table exists", status="verified",
                 observed_at="2026-12-22T10:00:00")
    valid = Evidence(
        source="catalog", statement="table exists", status="verified",
        observed_at="2026-12-22T10:00:00+00:00",
    )
    assert valid.status == "verified"


def test_result_contract_rejects_unknown_status():
    with pytest.raises(ValidationError):
        ModuleResult(request_id="r-1", module="profile", status="done")


def test_connection_request_accepts_missing_password_for_vault_lookup():
    request = ConnectionRequest(
        host="sql01", database="Reporting", username="reader"
    )
    assert request.password is None


def test_ask_request_bounds_question_size():
    with pytest.raises(ValidationError):
        AskRequest(
            host="sql01", database="Reporting", username="reader",
            model="local-model", question="x" * 4001,
        )


def test_scan_job_contract_accepts_only_known_lifecycle_states():
    from app.contracts import ScanJobState

    job = ScanJobState(
        job_id="job-1", source_key="source-1", status="succeeded",
        created_at=1.0, updated_at=2.0,
    )
    assert job.status == "succeeded"
    with pytest.raises(ValidationError):
        ScanJobState(job_id="job-2", source_key="source-1", status="unknown")
