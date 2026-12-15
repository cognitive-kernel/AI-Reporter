from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from app.config import get_settings
from app.hardware import detect_hardware, recommend_model
from app.knowledge import KnowledgeStore
from app.ollama import OllamaClient
from app.sqlserver import SqlServerCredentials, SqlServerError, connect, inspect_database

settings = get_settings()
app = FastAPI(title="AI-Reporter", version="0.1.0")
ollama = OllamaClient(settings.ollama_base_url, settings.ollama_timeout_seconds)
store = KnowledgeStore(settings.knowledge_db_path)

class ConnectionRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=1433, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)
    driver: str = "ODBC Driver 18 for SQL Server"

@app.get("/api/health")
def health():
    status = ollama.health()
    hardware = detect_hardware()
    return {"ollama": status, "hardware": hardware,
            "recommended_model": recommend_model(status.get("models", []), hardware.get("ram_available_gb"))}

@app.post("/api/database/scan")
def scan_database(request: ConnectionRequest):
    credentials = SqlServerCredentials(host=request.host, port=request.port,
        database=request.database, username=request.username, password=request.password,
        driver=request.driver, encrypt=settings.sql_encrypt,
        trust_server_certificate=settings.sql_trust_server_certificate)
    connection = None
    try:
        connection = connect(credentials)
        snapshot = inspect_database(connection)
        snapshot_id = store.save_snapshot(snapshot)
        return {"snapshot_id": snapshot_id, "coverage": snapshot["coverage"],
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
