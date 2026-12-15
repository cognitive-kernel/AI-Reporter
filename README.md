# AI-Reporter

A standalone, local-first SQL Server discovery and reporting assistant powered by Ollama. It has no runtime, import, package, process, or network dependency on Personal-AI-assistant. That repository was reviewed only to understand candidate Ollama and hardware-detection patterns. Installed models, GPU, RAM, and ODBC drivers are detected locally at runtime rather than assumed.

## Requirements
- Python 3.11+
- Microsoft SQL Server ODBC driver (the exact installed drivers appear in `GET /api/health`)
- SQL Server login with least-privilege metadata visibility and SELECT permissions only
- Ollama reachable at `http://127.0.0.1:11434` with at least one installed chat model

## Run (PowerShell)
```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8765
```
Open http://127.0.0.1:8765. API documentation is at /docs.

## Workflow
1. Open the local web UI and inspect Ollama, installed models, RAM, NVIDIA GPU (when nvidia-smi is available), and ODBC drivers.
2. Enter SQL Server connection details and scan catalog metadata.
3. Ask a question in Persian or another language. The selected Ollama model generates a single SELECT query; the SQL AST guard validates it; SQL Server executes it; and the local model summarizes the bounded result.
4. A lexical schema retriever selects relevant tables, columns, relationships, and procedure definitions from the full local metadata snapshot. Procedure string literals are redacted before being sent to the model.
5. The metadata snapshot is stored in local SQLite. Credentials and query result rows are not persisted.

## API
- `GET /api/health`: Ollama models and hardware/driver detection.
- `POST /api/database/scan`: scan catalog metadata.
- `GET /api/database/knowledge`: latest metadata snapshot.
- `POST /api/assistant/ask`: execute a guarded read-only question.

## Safety and limitations
`ApplicationIntent=ReadOnly` is a connection hint, not a security boundary. Use a dedicated SQL login with only required metadata visibility and SELECT grants; never use an administrator login. The SQL AST guard is defense in depth and does not replace database permissions. Query results are sent to the configured Ollama endpoint for summarization; keep Ollama local if data must not leave the machine. Do not expose the unauthenticated local API to untrusted networks.

The scanner covers database catalog metadata including schemas, objects, columns, keys, constraints, indexes, modules, triggers, synonyms, dependencies, sequences, types, principals, permissions, extended properties, external tables, partition schemes, and full-text indexes. Some catalog areas may be unavailable due to SQL Server edition/version or permissions. Encrypted module definitions, server-level objects, SQL Agent jobs, linked-server configuration, and external systems are not fully discoverable from a database-scoped connection.

Model recommendations are heuristic: Ollama model file size is compared with currently free RAM or NVIDIA VRAM. It is a candidate suggestion, not a guarantee of inference fit or speed. The current schema retriever is lexical; semantic embeddings and controlled opt-in data profiling are not yet implemented.

This is an actively developed baseline, not a production-certified release. SQL Server and Ollama integration must be validated on the target Windows machine before production use or merge to main.
