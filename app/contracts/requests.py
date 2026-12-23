"""Validated HTTP request contracts shared by the API boundary."""
from typing import Literal

from pydantic import BaseModel, Field


class ConnectionRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str | None = Field(default=None, max_length=1024)
    driver: str = Field(default="ODBC Driver 18 for SQL Server", max_length=128)
    force_rebuild: bool = False
    max_inference_batches: int | None = Field(default=None, ge=1, le=50)


class AskRequest(ConnectionRequest):
    model: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=4000)


class ConceptInferenceRequest(ConnectionRequest):
    max_inference_batches: int = Field(default=1, ge=1, le=50)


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
    sql_query_timeout_seconds: int = Field(default=30, ge=1, le=300)
    sql_max_rows: int = Field(default=500, ge=1, le=10000)
