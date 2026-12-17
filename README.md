# AI-Reporter

A standalone, local-first SQL Server discovery and reporting assistant powered by Ollama. It has no runtime, import, package, process, or network dependency on Personal-AI-assistant.

**Project progress and validation tracker:** [docs/PROJECT-STATUS.fa.md](docs/PROJECT-STATUS.fa.md) — implemented work, current validation, remaining tasks, known limitations, and continuation rules.

## Requirements
- Python 3.11+
- Microsoft SQL Server ODBC driver
- SQL Server login with catalog visibility and SELECT permissions only
- Ollama reachable at the configured URL with at least one installed chat model
- Windows Credential Manager for secure password persistence on Windows

## Run (PowerShell)
```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8765
```
Open http://127.0.0.1:8765. API documentation is at /docs.

## Capabilities
1. Inspect database metadata: schemas, tables, views, columns, data types, keys, constraints, indexes, foreign keys, modules, procedures, functions, triggers, synonyms, dependencies, sequences, types, permissions, extended properties, and other supported catalog areas.
2. Ask questions in Persian or other languages about database structure and actual data.
3. Generate guarded read-only SELECT queries, execute bounded reports, and produce natural-language summaries and result tables.
4. Return validated bar, line, and pie chart specifications when the question and result columns support a visualization.
5. Save editable connection preferences, selected Ollama model, Ollama URL, timeouts, row limits, and encryption options across restarts.

## Credential and data storage
- Non-secret preferences are stored locally in `data/settings.sqlite3`.
- SQL Server passwords are stored through the operating-system credential vault (Windows Credential Manager on Windows); they are never written to the preferences database, metadata snapshots, source code, or API responses.
- If a secure keyring backend is unavailable, the application refuses to save the password rather than falling back to plaintext.
- Metadata snapshots are stored locally in SQLite. Query result rows are not persisted.
- The password can be replaced by entering a new one or removed with the delete-settings action.

## API
- `GET /api/health`: Ollama models, selected/recommended model, hardware and driver detection.
- `GET /api/settings`, `PUT /api/settings`, `DELETE /api/settings`: read, save, and delete preferences (password is write-only).
- `POST /api/database/scan`: scan catalog metadata.
- `GET /api/database/knowledge`: latest metadata snapshot.
- `POST /api/assistant/ask`: guarded database question and report with optional chart specification.

## Safety and limitations
`ApplicationIntent=ReadOnly` is a connection hint, not a security boundary. Use a dedicated SQL login with only required metadata visibility and SELECT grants; never use an administrator login. The SQL AST guard is defense in depth and does not replace database permissions. Query results are sent to the configured Ollama endpoint for summarization; use a local Ollama endpoint if data must not leave the machine. Do not expose the unauthenticated local API to untrusted networks.

Catalog visibility depends on permissions, SQL Server version, and edition. Encrypted module definitions, server-level objects, SQL Agent jobs, linked-server configuration, and external systems are not fully discoverable from a database-scoped connection. Model recommendations are heuristic, not a guarantee of inference fit or speed. Each scan now builds a local profile for every discovered user table and its non-sensitive columns, recording SQL types and aggregate shapes from a bounded sample (up to 8 rows per table); raw sampled cell values are discarded and are not sent to Ollama. Open-vocabulary Ollama reasoning is grounded in cached schema profiles, data-shape hypotheses, and relationship evidence; object names are optional clues rather than prerequisites. Structural retrieval does not depend on a fixed business synonym list. This is not a full copy or exhaustive value dictionary of the database: live business totals and counts must still be calculated by guarded SELECT queries.

This is an actively developed baseline. Run automated tests and validate against the target Windows, SQL Server, and Ollama installation before production use or merging.
