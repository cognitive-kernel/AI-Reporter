from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore", validate_default=True)
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8765, ge=1, le=65535)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_timeout_seconds: int = Field(default=120, ge=5, le=600)
    ollama_embedding_model: str = ""
    sql_query_timeout_seconds: int = Field(default=30, ge=1, le=300)
    sql_max_rows: int = Field(default=500, ge=1, le=10000)
    sql_encrypt: bool = True
    sql_trust_server_certificate: bool = False
    knowledge_db_path: Path = PROJECT_ROOT / "data" / "knowledge.sqlite3"

    @field_validator("knowledge_db_path", mode="after")
    @classmethod
    def resolve_knowledge_db_path(cls, value: Path) -> Path:
        """Resolve relative storage paths against the repository, not the shell CWD.

        If an existing relative path is found in the current directory but not
        in the project, keep using it to avoid silently switching to an empty DB.
        """
        path = value.expanduser()
        if path.is_absolute():
            return path.resolve()

        project_path = (PROJECT_ROOT / path).resolve()
        working_path = path.resolve()
        if project_path.exists():
            return project_path
        if working_path.exists():
            return working_path
        return project_path


@lru_cache(maxsize=1)
def get_settings():
    return Settings()
