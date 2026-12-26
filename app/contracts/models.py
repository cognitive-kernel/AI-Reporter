"""Stable, versioned data contracts for independently testable engines."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

CONTRACT_VERSION = "1.0"


class ContractError(ValueError):
    """Raised when an engine input or output violates its public contract."""


class Evidence(BaseModel):
    """A traceable observation; hypotheses must never be represented as verified facts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str = Field(min_length=1, max_length=128)
    statement: str = Field(min_length=1, max_length=2000)
    status: Literal["verified", "hypothesis", "unknown"]
    observed_at: datetime | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @field_validator("observed_at")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("observed_at must include a timezone")
        return value


class ScanJobState(BaseModel):
    """Versioned public state returned by scan-job status endpoints."""

    model_config = ConfigDict(extra="allow")

    contract_version: str = "1.0"
    job_id: str = Field(min_length=1, max_length=128)
    source_key: str = Field(min_length=1, max_length=512)
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "completed"]
    stage: str = Field(default="queued", max_length=128)
    created_at: float | None = None
    updated_at: float | None = None
    checked_tables: list[str] = Field(default_factory=list)
    remaining_tables: list[str] = Field(default_factory=list)
    checked_table_count: int = Field(default=0, ge=0)
    remaining_table_count: int = Field(default=0, ge=0)
    total_tables: int = Field(default=0, ge=0)
    current_table: str | None = None
    events: list[dict[str, Any]] = Field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = Field(default=None, max_length=4000)
    error_type: str | None = Field(default=None, max_length=128)
    cancel_requested: bool = False


class ModuleRequest(BaseModel):
    """Common request envelope for a module boundary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal["1.0"] = CONTRACT_VERSION
    request_id: str = Field(min_length=1, max_length=128)
    operation: str = Field(min_length=1, max_length=128)
    payload: dict[str, Any] = Field(default_factory=dict)


class ModuleResult(BaseModel):
    """Common result envelope with explicit status and evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal["1.0"] = CONTRACT_VERSION
    request_id: str = Field(min_length=1, max_length=128)
    module: str = Field(min_length=1, max_length=128)
    status: Literal["success", "partial", "rejected", "error"]
    payload: dict[str, Any] = Field(default_factory=dict)
    evidence: tuple[Evidence, ...] = ()
    warnings: tuple[str, ...] = ()
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("created_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("created_at must include a timezone")
        return value


def validate_request(data: dict[str, Any]) -> ModuleRequest:
    """Parse an untrusted module request and normalize validation failures."""

    try:
        return ModuleRequest.model_validate(data)
    except ValidationError as exc:
        raise ContractError(str(exc)) from exc


def validate_result(data: dict[str, Any]) -> ModuleResult:
    """Parse a module result and normalize validation failures."""

    try:
        return ModuleResult.model_validate(data)
    except ValidationError as exc:
        raise ContractError(str(exc)) from exc


class ScanJobAccepted(BaseModel):
    """Stable response when a scan job is accepted or an active job is reused."""

    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=128)
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "completed"]
    reused: bool = False


class ScanJobCancellation(BaseModel):
    """Stable response for an accepted cooperative cancellation request."""

    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=128)
    status: Literal["cancel_requested"]


class SourceListResponse(BaseModel):
    """Public list of configured SQL Server sources without credential fields."""

    model_config = ConfigDict(extra="forbid")

    sources: list[dict[str, Any]] = Field(default_factory=list)
    active_source: dict[str, Any] | None = None


class ApiError(BaseModel):
    """Structured, secret-free error contract for API boundaries."""

    model_config = ConfigDict(extra="allow")

    detail: Any
    code: str | None = Field(default=None, max_length=128)
    error_type: str | None = Field(default=None, max_length=128)
    request_id: str | None = Field(default=None, max_length=128)
