# AI-Reporter

Independent local-first SQL Server discovery assistant using Ollama. No runtime, import, package, process, or network dependency on Personal-AI-assistant; that repository is only a research reference for Ollama/hardware patterns. Installed models are discovered from the local Ollama `/api/tags` endpoint, not assumed from configuration.

Python 3.11+, Microsoft SQL Server ODBC driver, SQL Server least-privilege login, and local Ollama are required. Run: `python -m pip install -e '.[dev]'` then `uvicorn app.main:app --host 127.0.0.1 --port 8765`. API docs: `/docs`; health: `/api/health`; metadata scan: `POST /api/database/scan`.

`ApplicationIntent=ReadOnly` is only a connection hint. Enforce safety with a dedicated SQL login granted only required metadata visibility and SELECT permissions. Never use administrator credentials. Initial baseline only: integration validation, UI, authentication, semantic retrieval, and broader catalog coverage remain follow-up work.
