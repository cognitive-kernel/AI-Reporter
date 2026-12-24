"""Compose concise natural-language answers exclusively from executed results."""
import json
from datetime import date, datetime
from decimal import Decimal
from numbers import Number
from typing import Callable


class AnswerComposer:
    @classmethod
    def _validated_chart(cls, chart, result):
        if not isinstance(chart, dict) or result.get("truncated"):
            return None
        chart_type = chart.get("type")
        x_key, y_key = chart.get("x_key"), chart.get("y_key")
        columns = result.get("columns", [])
        if (
            chart_type not in {"bar", "line", "pie", "doughnut", "area", "scatter"}
            or x_key not in columns or y_key not in columns or x_key == y_key
        ):
            return None
        rows = result.get("rows", [])
        if not rows:
            return None
        x_values = [row.get(x_key) for row in rows]
        y_values = [row.get(y_key) for row in rows]
        numeric_y = all(
            isinstance(value, (Number, Decimal)) and not isinstance(value, bool)
            for value in y_values
        )
        if not numeric_y:
            return None
        numeric_x = all(
            isinstance(value, (Number, Decimal)) and not isinstance(value, bool)
            for value in x_values
        )
        date_x = all(cls._is_date_value(value) for value in x_values)
        category_x = all(isinstance(value, str) and value.strip() for value in x_values)
        distinct_x = len({str(value) for value in x_values})
        if chart_type in {"line", "area"} and not date_x:
            return None
        if chart_type in {"bar", "pie", "doughnut"} and (
            not category_x or distinct_x < 2 or distinct_x > 12
        ):
            return None
        if chart_type in {"pie", "doughnut"} and (
            any(value < 0 for value in y_values) or sum(y_values) <= 0
        ):
            return None
        if chart_type == "scatter" and (not numeric_x or len(rows) < 2):
            return None
        return {"type": chart_type, "title": str(chart.get("title") or "گزارش نموداری")[:160],
                "x_key": x_key, "y_key": y_key}

    @staticmethod
    def _is_date_value(value):
        if isinstance(value, (date, datetime)):
            return True
        if not isinstance(value, str) or not value.strip():
            return False
        try:
            datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return True
        except ValueError:
            try:
                date.fromisoformat(value.strip()[:10])
                return True
            except ValueError:
                return False

    def compose_catalog(
        self, chat: Callable, opaque_catalog, question: str, model: str, result: dict,
    ) -> str:
        """Explain saved SQL Server metadata without claiming business semantics."""
        prompt_result = dict(result or {})
        original_rows = list(prompt_result.get("rows") or [])
        prompt_result["rows"] = original_rows[:30]
        prompt_result["prompt_rows_included"] = len(prompt_result["rows"])
        prompt_result["prompt_rows_truncated"] = (
            bool(prompt_result.get("prompt_rows_truncated"))
            or len(original_rows) > 30
        )
        summary = chat(opaque_catalog, question, model, [
            {"role": "system", "content": (
                "Explain the user's question using only the supplied saved SQL Server catalog "
                "metadata and static module AST evidence. Do not execute SQL or module code. "
                "Do not infer business meaning from object names, aliases, formulas or joins. "
                "Distinguish parsed syntax, declared catalog dependencies, and validated "
                "relationships. A projection marked formula_candidate is not an approved "
                "business formula. If the returned catalog rows are truncated, state that only "
                "the returned subset was inspected. If a definition is hidden, encrypted, dynamic "
                "or failed to parse, state that limitation. Do not invent object details. Respond in "
                "the language of the question."
            )},
            {"role": "user", "content": (
                f"Question: {question}\\nSaved catalog result JSON: "
                f"{json.dumps(prompt_result, ensure_ascii=False, default=str)[:20000]}"
            )},
        ], max_output_tokens=384)
        return opaque_catalog.restore_text(summary)

    def compose(self, chat: Callable, opaque_catalog, question: str, model: str, result: dict) -> str:
        summary = chat(opaque_catalog, question, model, [
            {"role": "system", "content": (
                "Write a clear database report answering the user's question using only "
                "the supplied query result. Include meaningful totals, comparisons, units, "
                "and caveats when supported. If no rows are returned, say so. If the "
                "result is truncated, explicitly state that the displayed rows are limited and "
                "do not present them as complete totals. Do not infer facts absent from the result. "
                "Respond in the language of the question."
            )},
            {"role": "user", "content": (
                f"Question: {question}\nResult JSON: "
                f"{json.dumps(result, ensure_ascii=False, default=str)[:20000]}"
            )},
        ], max_output_tokens=384)
        return opaque_catalog.restore_text(summary)
