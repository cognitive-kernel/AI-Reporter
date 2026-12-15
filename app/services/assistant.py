import json

from app.knowledge import SchemaRetriever
from app.ollama import OllamaClient, OllamaError
from app.sqlserver.query import execute_select


class AssistantError(RuntimeError):
    pass


class DatabaseAssistant:
    def __init__(self, ollama: OllamaClient, model: str, max_rows=500, timeout=30):
        if not model.strip():
            raise ValueError("An installed Ollama model must be selected")
        self.ollama, self.model = ollama, model
        self.max_rows, self.timeout = max_rows, timeout

    def answer(self, connection, question, schema_snapshot):
        if not question.strip() or len(question) > 4000:
            raise ValueError("Question must contain 1 to 4000 characters")
        retrieved = SchemaRetriever().retrieve(schema_snapshot, question)
        schema_context = SchemaRetriever.to_prompt_json(retrieved)
        messages = [
            {"role": "system", "content": (
                "You are a SQL Server reporting assistant. Return ONLY JSON with keys "
                "sql and explanation. sql must be exactly one read-only T-SQL SELECT query. "
                "Never use DML, DDL, EXEC, stored procedures, SELECT INTO, dynamic SQL, "
                "OPENROWSET, OPENQUERY, linked servers, sequence advancement, or side effects. "
                "Use only objects and columns present in the supplied catalog. If the catalog "
                "does not support the question, return {\"sql\": null, \"explanation\": "
                "\"Insufficient schema information\"}. Do not invent table or column names. "
                "Never request credentials or expose secrets."
            )},
            {"role": "user", "content": f"Database catalog JSON:\n{schema_context}\n\nQuestion:\n{question}"}
        ]
        try:
            raw = self.ollama.chat(self.model, messages)
            payload = self._parse(raw)
            sql = payload.get("sql")
            if not isinstance(sql, str) or not sql.strip():
                return {"answer": str(payload.get("explanation") or "برای پاسخ به این سؤال اطلاعات ساختاری کافی وجود ندارد."),
                        "sql": None, "data": None}
            result = execute_select(connection, sql, self.max_rows, self.timeout)
            summary = self.ollama.chat(self.model, [
                {"role": "system", "content": "Answer the user's database question using only the supplied query result. If no rows are returned, say so. Do not infer facts absent from the result. Respond in the language of the question."},
                {"role": "user", "content": f"Question: {question}\nResult JSON: {json.dumps(result, ensure_ascii=False, default=str)[:50000]}"}
            ])
            return {"answer": summary, "sql": result["sql"],
                    "data": {k: v for k, v in result.items() if k != "sql"}}
        except (OllamaError, ValueError) as exc:
            raise AssistantError(str(exc)) from exc

    @staticmethod
    def _parse(raw):
        text = raw.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AssistantError("Model did not return valid JSON") from exc
        if not isinstance(value, dict) or set(value) - {"sql", "explanation"}:
            raise AssistantError("Model response has an invalid structure")
        return value
