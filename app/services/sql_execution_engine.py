"""Safe one-pass SQL Server execution repair and revalidation."""
import logging
import math
from app.analysis.aggregation_safety import validate_aggregate_join_safety
from app.analysis.formula_safety import validate_aggregate_formula_safety
from app.observability import observe_sql_repair
from app.services.errors import AssistantError
import sqlglot
from sqlglot import exp

logger = logging.getLogger("ai_reporter.sql")


class SqlExecutionEngine:
    @staticmethod
    def _validate_query_parameters(sql, parameters):
        if not isinstance(parameters, list) or len(parameters) > 100:
            raise AssistantError("فهرست پارامترهای SQL نامعتبر یا بیش از حد مجاز است.")
        try:
            tree = sqlglot.parse_one(sql, read="tsql")
            placeholder_count = sum(
                isinstance(node, exp.Placeholder) for node in tree.walk()
            )
        except (sqlglot.errors.ParseError, ValueError) as exc:
            raise AssistantError("پارامترهای پرس‌وجو قابل اعتبارسنجی نیستند.") from exc
        if placeholder_count != len(parameters):
            raise AssistantError(
                "تعداد پارامترهای ارسالی با جای‌نگهدارهای SQL برابر نیست؛ "
                "برای جلوگیری از اجرای گزارش ناقص، پرس‌وجو اجرا نشد."
            )
        for value in parameters:
            if value is not None and type(value) not in {str, int, float, bool}:
                raise AssistantError("نوع یکی از پارامترهای SQL مجاز نیست.")
            if isinstance(value, float) and not math.isfinite(value):
                raise AssistantError("مقدار عددی غیرمحدود برای پارامتر SQL مجاز نیست.")
            if isinstance(value, str) and len(value) > 2048:
                raise AssistantError("طول یکی از پارامترهای SQL بیش از حد مجاز است.")
        return parameters

    @staticmethod
    def _validate_report_semantics(question_plan, semantic_dictionary, sql):
        """Validate aggregate SQL against the model's structured operation, not question words."""
        planned_operation = str(
            (question_plan or {}).get("semantic_operation") or "unknown"
        ).casefold()
        dictionary_operation = str(
            (semantic_dictionary or {}).get("operation") or "unknown"
        ).casefold()
        known_operations = {
            "unknown", "lookup", "list", "count", "distinct_count", "sum", "average", "minimum",
            "maximum", "grouped_count", "grouped_sum", "grouped_average",
            "distribution", "trend", "comparison", "existence", "scalar",
        }
        if (
            planned_operation in known_operations - {"unknown"}
            and dictionary_operation in known_operations - {"unknown"}
            and planned_operation != dictionary_operation
        ):
            raise AssistantError(
                "عملیات معنایی SQL با برنامه تحلیل سؤال مطابقت ندارد؛ اجرا متوقف شد."
            )
        operation = (
            planned_operation if planned_operation in known_operations - {"unknown"}
            else dictionary_operation
        )
        required_aggregates = {
            "count": "COUNT",
            "distinct_count": "COUNT",
            "grouped_count": "COUNT",
            "sum": "SUM",
            "grouped_sum": "SUM",
            "average": "AVG",
            "grouped_average": "AVG",
            "minimum": "MIN",
            "maximum": "MAX",
        }
        required = set((question_plan or {}).get("required_aggregates") or [])
        if not required and operation in required_aggregates:
            required.add(required_aggregates[operation])
        grouping_required = operation in {
            "grouped_count", "grouped_sum", "grouped_average",
            "distribution", "trend",
        }
        if not required and not grouping_required:
            return
        if operation == "distinct_count":
            try:
                tree = sqlglot.parse_one(sql, read="tsql")
            except sqlglot.errors.ParseError as exc:
                raise AssistantError(
                    "ساختار شمارش مقادیر یکتا قابل بررسی نیست؛ پرس‌وجو اجرا نشد."
                ) from exc
            has_distinct_count = any(
                isinstance(node, exp.Count)
                and isinstance(node.args.get("this"), exp.Distinct)
                for node in tree.walk()
            )
            if not has_distinct_count:
                raise AssistantError(
                    "برنامه معنایی شمارش مقادیر یکتا است؛ SQL باید "
                    "COUNT(DISTINCT column) داشته باشد، نه COUNT(*)."
                )
            return
        try:
            tree = sqlglot.parse_one(sql, read="tsql")
        except sqlglot.errors.ParseError as exc:
            raise AssistantError("ساختار گزارش تجمیعی قابل بررسی نیست؛ پرس‌وجو اجرا نشد.") from exc
        aggregate_functions = {
            str(node.sql_name()).upper()
            for node in tree.walk() if isinstance(node, exp.AggFunc)
        }
        if "COUNT_BIG" in aggregate_functions:
            aggregate_functions.add("COUNT")
        missing = sorted(required - aggregate_functions)
        if missing:
            raise AssistantError(
                "بر اساس برنامه معنایی، SQL باید توابع "
                + "، ".join(missing) + " را اجرا کند."
            )
        if grouping_required and tree.args.get("group") is None:
            raise AssistantError(
                "برنامه معنایی گزارش گروه‌بندی‌شده است؛ SQL باید GROUP BY داشته باشد."
            )

    def _repair_execution_failure(
        self, connection, question, schema_context, schema_snapshot, opaque_catalog,
        original_sql, payload, execution_error, question_plan,
        approved_business_rules_context, rules_by_id,
    ):
        """Repair one SQL Server execution failure, then repeat every safety gate."""
        observe_sql_repair()
        logger.info(
            "sql_repair_started",
            extra={
                "repair_attempt": 1,
                "failure_type": type(execution_error).__name__,
                "sql_length": len(str(original_sql or "")),
            },
        )
        safe_error = opaque_catalog.anonymize(str(execution_error))[:1200]
        messages = [
            {"role": "system", "content": (
                "Repair one failed SQL Server SELECT using only the supplied current schema "
                "and semantic evidence. The failed query was not accepted as a result. "
                "Do not weaken security rules, invent identifiers, joins, measures, units, "
                "or business formulas. Return exactly JSON with sql, parameters, chart, "
                "semantic_dictionary, business_rule_ids, post_query_calculations and explanation. If evidence is "
                "insufficient, return sql:null."
            )},
            {"role": "user", "content": (
                f"Question:\n{question}\nPrevious read-only SQL:\n"
                f"{opaque_catalog.anonymize(original_sql)}\nSQL Server error:\n{safe_error}"
                f"\nCurrent catalog and evidence:\n{schema_context}"
            )},
        ]
        raw = self._chat_name_blind(
            opaque_catalog, question, self.model, messages,
            response_format="json", max_output_tokens=768,
        )
        repaired_payload = self._restore_opaque_payload(self._parse(raw), opaque_catalog)
        if "post_query_calculations" not in repaired_payload:
            repaired_payload["post_query_calculations"] = payload.get(
                "post_query_calculations"
            )
        repaired_sql = repaired_payload.get("sql")
        if not isinstance(repaired_sql, str) or not repaired_sql.strip():
            raise AssistantError(
                str(repaired_payload.get("explanation") or "sql_repair_abstained")
            )
        repaired_sql = self.sql_guard.validate_read_only(repaired_sql)
        repaired_sql = opaque_catalog.restore_sql(repaired_sql)
        repaired_sql = self.sql_guard.validate_references(repaired_sql, schema_snapshot)
        if repaired_sql.strip().casefold() == original_sql.strip().casefold():
            raise AssistantError("sql_repair_returned_the_same_failed_query")
        parameters = self._validate_query_parameters(
            repaired_sql, repaired_payload.get("parameters", [])
        )
        selected_ids = repaired_payload.get("business_rule_ids", [])
        if (not isinstance(selected_ids, list)
                or any(isinstance(item, bool) or not isinstance(item, int) for item in selected_ids)
                or len(selected_ids) != len(set(selected_ids))):
            raise AssistantError("business_rule_ids_must_be_unique_integer_ids")
        from app.analysis.business_rule_compiler import (
            BusinessRuleCompileError, validate_query_uses_business_rule,
        )
        for approved in approved_business_rules_context:
            if approved.get("compiler_status") != "compiled_fragments_only":
                continue
            try:
                validate_query_uses_business_rule(
                    repaired_sql, parameters, approved["compiled"], require_filters=False
                )
            except BusinessRuleCompileError:
                continue
            if approved["id"] not in selected_ids:
                raise AssistantError("approved_business_rule_omitted_after_sql_repair")
        rule_validation = []
        for rule_id in selected_ids:
            rule = rules_by_id.get(rule_id)
            if not rule or rule.get("compiler_status") != "compiled_fragments_only":
                raise AssistantError("business_rule_id_not_approved_or_compilable")
            conformance = validate_query_uses_business_rule(
                repaired_sql, parameters, rule["compiled"]
            )
            rule_validation.append({
                "id": rule_id, "candidate_name": rule["candidate_name"],
                "conformance": conformance,
            })
        self._validate_report_semantics(
            question_plan, repaired_payload.get("semantic_dictionary"), repaired_sql
        )
        validate_aggregate_join_safety(repaired_sql, schema_snapshot)
        approved_formulas = self._approved_business_formula_context(schema_snapshot)
        approved_formulas.extend({
            "schema_name": rules_by_id[item["id"]]["schema_name"],
            "table_name": rules_by_id[item["id"]]["table_name"],
            "expression": rules_by_id[item["id"]]["compiled"]["measure_sql"],
        } for item in rule_validation)
        validate_aggregate_formula_safety(repaired_sql, approved_formulas)
        result = self.sql_executor.execute(
            connection, repaired_sql, max_rows=self.max_rows, timeout=self.timeout,
            parameters=parameters,
        )
        observe_sql_repair(True)
        logger.info(
            "sql_repair_succeeded",
            extra={
                "repair_attempt": 1,
                "result_row_count": len(result.get("rows") or []),
                "result_truncated": bool(result.get("truncated")),
            },
        )
        return repaired_payload, repaired_sql, parameters, rule_validation, result


