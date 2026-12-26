import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _imports(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]


def test_assistant_pipeline_uses_domain_boundaries_not_concrete_adapters():
    imports = _imports("app/services/assistant.py")
    modules = {node.module for node in imports}
    assert "app.ollama" not in modules
    assert "app.sqlserver.query" not in modules
    assert "app.security" not in modules
    assert "app.analysis.claim_validation" not in modules


def test_incremental_sync_consumers_use_public_contracts():
    source = (ROOT / "app/services/database_runtime.py").read_text(encoding="utf-8")
    assert "_tracking_state" not in source
    assert "_tracking_tables" not in source
    assert "inspect.signature" not in source
    assert "tracking_state" in source
    assert "tracking_tables" in source


def test_http_route_modules_are_independent_routers():
    for path in (
        "app/routes/sources.py", "app/routes/settings.py",
        "app/routes/scan_jobs.py", "app/routes/ui.py", "app/routes/health.py",
        "app/routes/domain.py", "app/routes/scan.py", "app/routes/assistant.py",
    ):
        source = (ROOT / path).read_text(encoding="utf-8")
        assert "APIRouter(" in source
        assert "@router." in source


def test_main_registers_routers_without_declaring_http_endpoints():
    source = (ROOT / "app/main.py").read_text(encoding="utf-8")
    assert "app.include_router(" in source
    assert not any(
        line.startswith(("@app.get(", "@app.post(", "@app.put(", "@app.delete("))
        for line in source.splitlines()
    )
    domain_routes = (ROOT / "app/routes/domain.py").read_text(encoding="utf-8")
    assert "import app.main" not in domain_routes
    assert "request.app.state.handlers" in domain_routes


def test_assistant_is_a_thin_composition_root():
    source = (ROOT / "app/services/assistant.py").read_text(encoding="utf-8")
    assert len(source.splitlines()) < 100
    assert "class DatabaseAssistant" in source
    assert "class AnswerPipeline" not in source
    for module in (
        "answer_pipeline.py", "answer_composer.py", "business_semantics_engine.py",
        "date_context.py", "discovery_engine.py", "discovery_evidence_engine.py",
        "discovery_support.py", "llm_chat_engine.py", "question_planning_engine.py",
        "sql_execution_engine.py", "sql_executor.py", "sql_guard.py", "sql_planner.py",
    ):
        assert (ROOT / "app/services" / module).is_file()

def test_fastapi_entrypoint_is_a_thin_composition_root():
    source = (ROOT / "app/main.py").read_text(encoding="utf-8")
    assert len(source.splitlines()) < 300
    for handler in ("def scan_database", "def ask_database", "def multi_source_report"):
        assert handler not in source
    runtime = (ROOT / "app/services/database_runtime.py").read_text(encoding="utf-8")
    assert "def build_database_handlers" in runtime
    assert "class _ModuleProxy" in runtime

def test_domain_runtime_does_not_depend_on_fastapi():
    source = (ROOT / "app/services/database_runtime.py").read_text(encoding="utf-8")
    assert "fastapi" not in source.casefold()
    assert "DomainError" in source
    boundary = (ROOT / "app/main.py").read_text(encoding="utf-8")
    assert "exception_handler(DomainError)" in boundary
