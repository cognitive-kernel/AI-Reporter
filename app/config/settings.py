from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict



PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        validate_default=True,
    )
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8765, ge=1, le=65535)
    app_api_token: str = Field(default="", repr=False)
    app_auth_required: bool = False
    app_require_https: bool = False
    app_trusted_proxy_ips: str = "127.0.0.1"
    app_credentials_master_key: str = Field(default="", repr=False)
    credential_vault_path: Path = Path(__file__).resolve().parents[2] / "data" / "credentials.vault"
    app_rate_limit_per_minute: int = Field(default=120, ge=10, le=10000)
    scan_job_timeout_seconds: int = Field(default=604800, ge=60, le=1209600)
    scan_profile_sample_rows: int = Field(default=16, ge=1, le=500)
    scan_profile_max_seconds: int = Field(default=180, ge=30, le=3600)
    scan_deep_profile_sample_rows: int = Field(default=128, ge=8, le=2000)
    scan_deep_profile_max_seconds: int = Field(default=45, ge=5, le=1800)
    scan_view_profile_max_seconds: int = Field(default=45, ge=10, le=900)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_fallback_base_url: str = ""
    ollama_timeout_seconds: int = Field(default=120, ge=5, le=600)
    llm_retry_attempts: int = Field(default=2, ge=1, le=3)
    ollama_num_ctx: int = Field(default=8192, ge=2048, le=131072)
    assistant_prompt_budget_tokens: int = Field(default=7424, ge=512, le=120000)
    ollama_embedding_model: str = ""
    llm_model_quality_profiles_json: str = Field(default="{}", repr=False, max_length=20000)
    sql_query_timeout_seconds: int = Field(default=30, ge=1, le=300)
    sql_repair_max_attempts: int = Field(default=1, ge=0, le=1)
    sql_max_rows: int = Field(default=500, ge=1, le=10000)
    sql_encrypt: bool = True
    sql_trust_server_certificate: bool = False
    knowledge_db_path: Path = Path(__file__).resolve().parents[2] / "data" / "knowledge.sqlite3"

    @field_validator("knowledge_db_path", mode="after")
    @classmethod
    def resolve_knowledge_db_path(cls, value: Path) -> Path:
        """Keep relative storage paths stable when launched outside the project root."""
        value = value.expanduser()
        if value.is_absolute():
            return value.resolve()
        working_directory_path = value.resolve()
        project_path = (PROJECT_ROOT / value).resolve()
        if working_directory_path.exists():
            return working_directory_path
        return project_path

    @field_validator("credential_vault_path", mode="after")
    @classmethod
    def resolve_credential_vault_path(cls, value: Path) -> Path:
        value = value.expanduser()
        if value.is_absolute():
            return value.resolve()
        working_directory_path = value.resolve()
        if working_directory_path.exists():
            return working_directory_path
        return (PROJECT_ROOT / value).resolve()

    @field_validator("app_api_token")
    @classmethod
    def validate_api_token(cls, value):
        value = value.strip()
        if value and len(value) < 32:
            raise ValueError("APP_API_TOKEN must contain at least 32 characters")
        return value

    @field_validator("app_credentials_master_key")
    @classmethod
    def validate_credentials_master_key(cls, value):
        import base64
        value = value.strip()
        if value:
            try:
                decoded = base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)
            except (ValueError, UnicodeEncodeError) as exc:
                raise ValueError("APP_CREDENTIALS_MASTER_KEY must be valid URL-safe base64") from exc
            if len(decoded) != 32:
                raise ValueError("APP_CREDENTIALS_MASTER_KEY must decode to exactly 32 bytes")
        return value

    @model_validator(mode="after")
    def require_auth_for_network_bind(self):
        host = self.app_host.strip().strip("[]").casefold()
        is_loopback = host == "localhost"
        try:
            is_loopback = is_loopback or ip_address(host).is_loopback
        except ValueError:
            pass
        if (not is_loopback or self.app_auth_required or self.app_require_https) and not self.app_api_token:
            raise ValueError("Network/service mode requires APP_API_TOKEN (32+ characters)")
        if self.assistant_prompt_budget_tokens >= self.ollama_num_ctx:
            raise ValueError("ASSISTANT_PROMPT_BUDGET_TOKENS must be smaller than OLLAMA_NUM_CTX")
        return self


@lru_cache(maxsize=1)
def get_settings():
    return Settings()
