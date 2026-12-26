from app.llm import LLMProvider
from app.services.claim_validator import ClaimValidator
from app.services.discovery_engine import DiscoveryEngine
from app.services.question_planning_engine import QuestionPlanningEngine
from app.services.sql_execution_engine import SqlExecutionEngine
from app.services.llm_chat_engine import LLMChatEngine
from app.services.errors import AssistantError
from app.services.business_semantics_engine import BusinessSemanticsEngine
from app.services.answer_pipeline import AnswerPipeline
from app.services.sql_guard import SqlGuard
from app.services.answer_composer import AnswerComposer
from app.services.sql_executor import SqlExecutor
from app.services.sql_planner import SqlPlanner
from app.services.date_context import resolve_persian_dates, resolve_persian_month_ranges

__all__ = [
    "AssistantError", "DatabaseAssistant",
    "resolve_persian_dates", "resolve_persian_month_ranges",
]


class DatabaseAssistant(
    LLMChatEngine, DiscoveryEngine, QuestionPlanningEngine,
    SqlExecutionEngine, BusinessSemanticsEngine, AnswerPipeline,
):
    """Compose independent reasoning, discovery, safety and answer stages."""

    def __init__(
        self,
        ollama: LLMProvider,
        model: str,
        max_rows: int = 500,
        timeout: int = 30,
        knowledge_store=None,
        snapshot_id: int | None = None,
        embedding_model: str = "",
        prompt_budget_tokens: int = 7424,
        sql_repair_max_attempts: int = 1,
    ) -> None:
        if not model.strip():
            raise ValueError("An installed Ollama model must be selected")
        self.ollama, self.model = ollama, model
        self.sql_executor = SqlExecutor()
        self.sql_planner = SqlPlanner()
        self.sql_guard = SqlGuard()
        self.claim_validator = ClaimValidator()
        self.answer_composer = AnswerComposer()
        self.max_rows, self.timeout = max_rows, timeout
        self.knowledge_store, self.snapshot_id = knowledge_store, snapshot_id
        self.embedding_model = str(embedding_model or "").strip()
        self.prompt_budget_tokens = max(512, int(prompt_budget_tokens))
        self.sql_repair_max_attempts = max(0, min(int(sql_repair_max_attempts), 1))

    @staticmethod
    def _validated_chart(chart, result):
        """Compatibility facade for chart validation owned by AnswerComposer."""
        return AnswerComposer._validated_chart(chart, result)

