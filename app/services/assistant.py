import json
from decimal import Decimal
from numbers import Number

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
        metadata_answer = self._answer_metadata_count(question, schema_snapshot)
        if metadata_answer is not None:
            return metadata_answer
        table_answer = self._answer_table_candidates(question, schema_snapshot)
        if table_answer is not None:
            return table_answer
        retrieved = SchemaRetriever().retrieve(schema_snapshot, question)
        schema_context = SchemaRetriever.to_prompt_json(retrieved)
        messages = [
            {"role": "system", "content": (
                "You are an expert SQL Server database analyst and reporting assistant. "
                "Return ONLY JSON with keys sql, explanation, and chart. sql must be exactly "
                "one read-only T-SQL SELECT query. Never use DML, DDL, EXEC, stored procedures, "
                "SELECT INTO, dynamic SQL, OPENROWSET, OPENQUERY, linked servers, sequence "
                "advancement, or side effects. Use only objects and columns present in the "
                "supplied catalog. If the catalog does not support the question, return "
                "{\"sql\":null,\"explanation\":\"Insufficient schema information\","
                "\"chart\":null}. Do not invent table or column names. Never request "
                "credentials or expose secrets. Support questions about database structure, "
                "schemas, tables, views, columns, data types, keys, constraints, indexes, "
                "relationships, procedures, functions, triggers, permissions, and actual "
                "stored data. For data questions write useful aggregate/report SELECT queries "
                "when appropriate. For chart/report requests, chart may be an object with "
                "type (bar, line, pie, doughnut, area, or scatter), title, x_key, and y_key using exact result column "
                "names; otherwise chart must be null. Choose a chart only when result columns "
                "support it. Do not return Markdown or prose outside JSON."
            )},
            {"role": "user", "content": f"Database catalog JSON:\n{schema_context}\n\nQuestion:\n{question}"}
        ]
        try:
            raw = self.ollama.chat(self.model, messages, response_format="json")
            payload = self._parse(raw)
            sql = payload.get("sql")
            if not isinstance(sql, str) or not sql.strip():
                return {"answer": str(payload.get("explanation") or
                    "برای پاسخ به این سؤال اطلاعات ساختاری کافی وجود ندارد."),
                    "sql": None, "data": None, "chart": None}
            result = execute_select(connection, sql, self.max_rows, self.timeout)
            summary = self.ollama.chat(self.model, [
                {"role": "system", "content": (
                    "Write a clear database report answering the user's question using only "
                    "the supplied query result. Include meaningful totals, comparisons, units, "
                    "and caveats when supported. If no rows are returned, say so. Do not infer "
                    "facts absent from the result. Respond in the language of the question."
                )},
                {"role": "user", "content": (
                    f"Question: {question}\nResult JSON: "
                    f"{json.dumps(result, ensure_ascii=False, default=str)[:50000]}"
                )}
            ])
            chart = self._validated_chart(payload.get("chart"), result)
            return {"answer": summary, "sql": result["sql"],
                    "data": {k: v for k, v in result.items() if k != "sql"},
                    "chart": chart}
        except (OllamaError, ValueError) as exc:
            raise AssistantError(str(exc)) from exc

    @staticmethod
    def _answer_table_candidates(question, snapshot):
        normalized = question.replace("ي", "ی").replace("ك", "ک").casefold()
        asks_table_name = (
            any(term in normalized for term in ("اسم", "نام", "کدوم", "کدام", "چیست", "چیه"))
            and any(term in normalized for term in ("جدول", "تیبل", "table"))
        )
        asks_sales = any(term in normalized for term in ("فروش", "sales", "sale"))
        if not (asks_table_name and asks_sales):
            return None

        catalog = snapshot.get("catalog", {})
        objects = catalog.get("objects", [])
        candidates = []
        seen = set()
        for obj in objects:
            if obj.get("type") != "U":
                continue
            schema = str(obj.get("schema_name") or "")
            name = str(obj.get("name") or "")
            if not (schema.casefold().startswith("sls") or
                    any(term in name.casefold() for term in ("sales", "sale"))):
                continue
            full_name = f"{schema}.{name}" if schema else name
            if full_name.casefold() not in seen:
                seen.add(full_name.casefold())
                candidates.append(full_name)

        candidates.sort(key=str.casefold)
        if not candidates:
            return {
                "answer": "در کاتالوگ اسکن‌شده، جدول کاربری منطبق با نام‌گذاری فروش پیدا نشد.",
                "sql": None, "data": {"source": "saved_database_catalog", "candidates": []},
                "chart": None,
            }
        shown = candidates[:40]
        answer = (
            "جدول‌های کاربری موجود در Schemaهای با پیشوند SLS یا دارای نام Sales/Sale "
            "در کاتالوگ دیتابیس پیدا شدند. این‌ها نامزدهای مرتبط با فروش هستند؛ "
            "از روی نام به‌تنهایی نمی‌توان یک جدول را به‌عنوان جدول اصلی فروش تأیید کرد:\\n"
            + "\\n".join(f"- [{name}]" for name in shown)
        )
        if len(candidates) > len(shown):
            answer += f"\\nو {len(candidates) - len(shown)} جدول دیگر."
        return {
            "answer": answer, "sql": None,
            "data": {"source": "saved_database_catalog", "candidate_count": len(candidates),
                     "candidates": shown},
            "chart": None,
        }

    @staticmethod
    def _answer_metadata_count(question, snapshot):
        normalized = question.replace("ي", "ی").replace("ك", "ک").casefold()
        asks_count = any(term in normalized for term in ("تعداد", "چند", "count", "how many"))
        asks_tables = any(term in normalized for term in ("جدول", "تیبل", "table"))
        if not (asks_count and asks_tables):
            return None

        catalog = snapshot.get("catalog", {})
        table_count = len(catalog.get("table_details", []))
        return {
            "answer": f"تعداد جدول‌های کاربری دیتابیس برابر با {table_count:,} عدد است.",
            "sql": None,
            "data": {"table_count": table_count, "source": "saved_database_catalog"},
            "chart": None,
        }

    @staticmethod
    def _validated_chart(chart, result):
        if not isinstance(chart, dict):
            return None
        chart_type = chart.get("type")
        x_key, y_key = chart.get("x_key"), chart.get("y_key")
        columns = result.get("columns", [])
        if chart_type not in {"bar", "line", "pie", "doughnut", "area", "scatter"} or x_key not in columns or y_key not in columns:
            return None
        rows = result.get("rows", [])
        numeric = [row.get(y_key) for row in rows]
        if not numeric or not all(isinstance(value, (Number, Decimal)) and not isinstance(value, bool)
                                  for value in numeric):
            return None
        return {"type": chart_type, "title": str(chart.get("title") or "گزارش نموداری")[:160],
                "x_key": x_key, "y_key": y_key}

    @staticmethod
    def _parse(raw):
        text = raw.strip()
        import re
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        start = text.find("{")
        if start < 0:
            raise AssistantError("Model did not return a JSON object")
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise AssistantError("Model did not return valid JSON") from exc
        if not isinstance(value, dict) or set(value) - {"sql", "explanation", "chart"}:
            raise AssistantError("Model response has an invalid structure")
        return value
