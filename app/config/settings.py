from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8765, ge=1, le=65535)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_timeout_seconds: int = Field(default=120, ge=5, le=600)
    ollama_embedding_model: str = ""
    sql_query_timeout_seconds: int = Field(default=30, ge=1, le=300)
    sql_max_rows: int = Field(default=500, ge=1, le=10000)
    sql_encrypt: bool = True
    sql_trust_server_certificate: bool = False
    knowledge_db_path: Path = Path(__file__).resolve().parents[2] / "data" / "knowledge.sqlite3"


@lru_cache(maxsize=1)
def get_settings():
    return Settings()
