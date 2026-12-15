from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.config import get_settings
from app.hardware import detect_hardware, recommend_model
from app.knowledge import KnowledgeStore
from app.ollama import OllamaClient
from app.services.assistant import AssistantError, DatabaseAssistant
from app.sqlserver import SqlServerCredentials, SqlServerError, connect, inspect_database

settings = get_settings()
app = FastAPI(title="AI-Reporter", version="0.2.1")
ollama = OllamaClient(settings.ollama_base_url, settings.ollama_timeout_seconds)
store = KnowledgeStore(settings.knowledge_db_path)
STATIC_DIR = Path(__file__).parent / "static"


class ConnectionRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)
    driver: str = Field(default="ODBC Driver 18 for SQL Server", max_length=128)


class AskRequest(ConnectionRequest):
    model: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=4000)


def _credentials(request):
    return SqlServerCredentials(host=request.host, port=request.port,
        database=request.database, username=request.username, password=request.password,
        driver=request.driver, encrypt=settings.sql_encrypt,
        trust_server_certificate=settings.sql_trust_server_certificate)


def _database_identity(request):
    return {"host": request.host.casefold(), "port": request.port, "database": request.database}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health():
    status = ollama.health()
    hardware = detect_hardware()
    return {"ollama": status, "hardware": hardware,
            "recommended_model": recommend_model(status.get("models", []),
                hardware.get("ram_available_gb"), hardware.get("gpu"))}


@app.post("/api/database/scan")
def scan_database(request: ConnectionRequest):
    connection = None
    try:
        connection = connect(_credentials(request))
        snapshot = inspect_database(connection)
        snapshot["source"] = _database_identity(request)
        snapshot_id = store.save_snapshot(snapshot)
        return {"snapshot_id": snapshot_id, "source": snapshot["source"],
            "coverage": snapshot["coverage"],
            "catalog_counts": {key: len(value) for key, value in snapshot["catalog"].items()}}
    except (SqlServerError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if connection is not None:
            connection.close()


@app.get("/api/database/knowledge")
def database_knowledge():
    snapshot = store.latest_snapshot()
    if snapshot is None:
        raise HTTPException(status_code=404, detail="No database metadata snapshot exists")
    return snapshot


@app.post("/api/assistant/ask")
def ask_database(request: AskRequest):
    snapshot = store.latest_snapshot()
    if snapshot is None:
        raise HTTPException(status_code=409, detail="ابتدا ساختار دیتابیس را اسکن کنید.")
    if snapshot.get("source") != _database_identity(request):
        raise HTTPException(status_code=409,
            detail="ساختار ذخیره‌شده متعلق به این دیتابیس نیست؛ ابتدا همین دیتابیس را اسکن کنید.")
    installed = ollama.health()
    names = {item.get("name") for item in installed.get("models", []) if isinstance(item, dict)}
    if not installed.get("available") or request.model not in names:
        raise HTTPException(status_code=400, detail="مدل انتخاب‌شده در Ollama نصب یا در دسترس نیست.")
    connection = None
    try:
        connection = connect(_credentials(request))
        assistant = DatabaseAssistant(ollama, request.model,
            max_rows=settings.sql_max_rows, timeout=settings.sql_query_timeout_seconds)
        return assistant.answer(connection, request.question, snapshot)
    except (SqlServerError, AssistantError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if connection is not None:
            connection.close()
