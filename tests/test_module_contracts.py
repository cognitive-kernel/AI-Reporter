from datetime import datetime, timezone

import pytest

from app.contracts import (
    CONTRACT_VERSION,
    ContractError,
    Evidence,
    ModuleRequest,
    ModuleResult,
    validate_request,
    validate_result,
)


def test_request_uses_explicit_version_and_rejects_unknown_fields():
    request = validate_request({
        "request_id": "req-1",
        "operation": "profile",
        "payload": {"table": "dbo.Items"},
    })

    assert isinstance(request, ModuleRequest)
    assert request.contract_version == CONTRACT_VERSION == "1.0"
    assert request.payload["table"] == "dbo.Items"
    with pytest.raises(ContractError):
        validate_request({
            "request_id": "req-2",
            "operation": "profile",
            "unexpected": True,
        })


def test_result_preserves_evidence_status_and_request_correlation():
    result = validate_result({
        "request_id": "req-1",
        "module": "data_profiler",
        "status": "partial",
        "payload": {"profiled_tables": 2},
        "evidence": [{
            "source": "sqlserver_catalog",
            "statement": "Two tables were profiled",
            "status": "verified",
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }],
        "warnings": ["One table could not be sampled"],
    })

    assert isinstance(result, ModuleResult)
    assert result.evidence[0].status == "verified"
    assert result.status == "partial"


def test_hypothesis_cannot_be_misrepresented_as_verified_by_default():
    evidence = Evidence(
        source="structural_roles",
        statement="Candidate may be a document header",
        status="hypothesis",
    )

    assert evidence.status == "hypothesis"
    assert evidence.observed_at is None


def test_contract_rejects_naive_timestamps_and_extra_output_fields():
    with pytest.raises(ValueError):
        Evidence(
            source="test",
            statement="Observed",
            status="verified",
            observed_at=datetime(2026, 12, 16),
        )

    with pytest.raises(ContractError):
        validate_result({
            "request_id": "req-1",
            "module": "engine",
            "status": "success",
            "debug_secret": "must-not-cross-boundary",
        })
