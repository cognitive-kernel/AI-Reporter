import json

import pytest

from app.analysis.opaque_catalog import OpaqueCatalog
from app.services.assistant import AssistantError, DatabaseAssistant


def _question_plan(
    action="data_report", semantic_operation="unknown", required_aggregates=None,
    catalog_request=None, search_stored_values=False,
    include_document_lifecycle=False, clarifying_question="",
):
    return json.dumps({
        "action": action,
        "confidence": 0.99,
        "semantic_operation": semantic_operation,
        "required_aggregates": required_aggregates or [],
        "catalog_request": catalog_request,
        "search_stored_values": search_stored_values,
        "include_document_lifecycle": include_document_lifecycle,
        "clarifying_question": clarifying_question,
        "rationale": "Selected from supplied database evidence.",
    }, ensure_ascii=False)


class FakeOllama:
    def __init__(self, replies):
        self.replies = list(replies)
        self.messages = []
        self.opaque_catalog = OpaqueCatalog(_snapshot())

    def chat(self, model, messages, response_format=None, **kwargs):
        self.messages.append(messages)
        is_question_planner = any(
            message.get("role") == "system"
            and "You are the question planner" in message.get("content", "")
            for message in messages
        )
        if is_question_planner:
            candidate = self.replies[0] if self.replies else None
            try:
                candidate_payload = json.loads(candidate) if isinstance(candidate, str) else {}
            except json.JSONDecodeError:
                candidate_payload = {}
            if isinstance(candidate_payload, dict) and "action" in candidate_payload:
                reply = self.replies.pop(0)
            else:
                reply = _question_plan()
        else:
            reply = self.replies.pop(0)
        if self.opaque_catalog is not None and isinstance(reply, str):
            try:
                payload = json.loads(reply)
            except json.JSONDecodeError:
                return reply
            sql = payload.get("sql") if isinstance(payload, dict) else None
            if isinstance(sql, str):
                try:
                    import sqlglot
                    from sqlglot import exp
                    statements = [
                        item for item in sqlglot.parse(sql, read="tsql")
                        if item is not None
                    ]
                    if len(statements) == 1 and isinstance(statements[0], exp.Query):
                        payload["sql"] = self.opaque_catalog.anonymize(sql)
                except (sqlglot.errors.ParseError, ValueError):
                    pass
            return json.dumps(payload, ensure_ascii=False)
        return reply


class FakeCursor:
    description = [("id",)]

    def __init__(self):
        self.closed = False
        self.timeout = None

    def execute(self, sql):
        self.sql = sql

    def fetchmany(self, size):
        return getattr(self, "rows", [(7,)])

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()
        self.cursor_called = False

    def cursor(self):
        self.cursor_called = True
        return self.fake_cursor


def _snapshot():
    return {"catalog": {
        "objects": [{"schema_name": "dbo", "name": "Orders", "type_desc": "USER_TABLE"}],
        "columns": [{"schema_name": "dbo", "object_name": "Orders", "column_name": "id"}]
    }}


def test_ordinary_planner_receives_name_independent_document_lifecycle_candidates(monkeypatch):
    profile = {
        "method": "test_profile",
        "table_identity_map": {"T1": {"schema": "dbo", "table": "Orders"}},
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "Orders",
            "column_count": 4,
            "profiled_column_count": 4,
            "sampled_rows": 8,
            "relationship_count": 1,
            "columns": [
                {"column": "A1", "data_type": "bigint", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 8,
                 "sample_distinct_ratio": 1.0},
                {"column": "B7", "data_type": "datetime2", "semantic_roles": ["date"]},
                {"column": "C4", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 2,
                 "sample_distinct_ratio": 0.25},
                {"column": "D3", "data_type": "decimal", "semantic_roles": []},
            ],
        }],
        "data_relationships": {"relationships": [{
            "from_table_id": "T1", "to_table_id": "T2",
            "evidence_type": "sampled_value_overlap", "verified": False,
        }]},
    }
    semantic_map = {
        "method": "semantic_map_v5",
        "table_count": 1,
        "business_concept_evidence": {"hypothesis_count": 0, "hypotheses": []},
        "structural_role_evidence": {"hypothesis_count": 0, "hypotheses": []},
        "data_shape_evidence": {"hypothesis_count": 0, "hypotheses": []},
        "data_relationship_evidence": {"relationships": []},
        "data_relationship_count": 0,
        "document_lifecycle_evidence": {
            "candidate_count": 1,
            "truncated": False,
            "candidates": [{
                "table_id": "T1",
                "schema": "dbo",
                "table": "Orders",
                "candidate_role": "opaque_process_lifecycle_candidate",
                "status_columns": [],
                "categorical_state_candidate_columns": ["C4"],
                "validated": False,
                "evidence": [
                    "date_numeric_relationship_shape",
                    "low_cardinality_categorical_column_shape",
                ],
            }],
        },
    }

    class FakeStore:
        def get_cached_analysis(self, snapshot_id, category, version):
            if category == "table_profile":
                return profile
            if category == "semantic_map":
                return semantic_map
            return None

    ollama = FakeOllama([
        _question_plan(
            action="document_lifecycle",
            semantic_operation="list",
            include_document_lifecycle=True,
        ),
        json.dumps({"sql": "SELECT A1 AS id FROM dbo.Orders", "explanation": ""}),
        "one row",
    ])
    ollama.base_url = "http://127.0.0.1:11434"

    from app.analysis import document_lifecycle

    assert DatabaseAssistant._ollama_endpoint_is_loopback(ollama)
    live_status_calls = []

    def fake_live_status_evidence(
        connection, profile_arg, snapshot_arg, lifecycle_arg,
        timeout, max_elapsed_seconds, max_queries,
    ):
        live_status_calls.append({
            "profile": profile_arg,
            "snapshot": snapshot_arg,
            "lifecycle": lifecycle_arg,
            "timeout": timeout,
            "max_elapsed_seconds": max_elapsed_seconds,
            "max_queries": max_queries,
        })
        return {
            "method": "live_grouped_document_status_scan_v1",
            "status": "complete",
            "complete": True,
            "eligible_status_column_count": 1,
            "scanned_status_column_count": 1,
            "failed_status_column_count": 0,
            "status_tables": [{
                "table": "Orders",
                "column": "C4",
                "status_values": [{"status_value": "Approved", "row_count": 8}],
            }],
            "validated_transition_count": 0,
            "transition_order_validated": False,
            "persisted": False,
            "raw_rows_disclosed": False,
        }

    monkeypatch.setattr(
        document_lifecycle, "collect_live_status_frequencies",
        fake_live_status_evidence,
    )
    snapshot = {
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "Orders", "type_desc": "USER_TABLE"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "Orders", "column_name": "A1"},
                {"schema_name": "dbo", "object_name": "Orders", "column_name": "B7"},
                {"schema_name": "dbo", "object_name": "Orders", "column_name": "C4"},
                {"schema_name": "dbo", "object_name": "Orders", "column_name": "D3"},
            ],
        }
    }

    ollama.opaque_catalog = OpaqueCatalog(snapshot)
    result = DatabaseAssistant(
        ollama, "local-model", knowledge_store=FakeStore(), snapshot_id=1
    ).answer(FakeConnection(), "چرخه وضعیت اسناد", snapshot)

    prompt = json.dumps(ollama.messages[-2], ensure_ascii=False)
    assert result["answer"] == "one row"
    assert len(live_status_calls) == 1
    assert live_status_calls[0]["lifecycle"]["candidate_count"] == 1
    assert "document_lifecycle_hypotheses" in prompt
    assert "opaque_process_lifecycle_candidate" in prompt
    assert "low_cardinality_categorical_column_shape" in prompt
    assert "transition order is unverified" in prompt
    assert "Approved" in prompt
    assert "live_grouped_document_status_scan_v1" in prompt
    assert "persisted" in prompt
    assert "raw_values_disclosed" in prompt


def test_data_report_requires_manual_scan_when_local_profile_is_missing():
    class EmptyKnowledgeStore:
        def get_cached_analysis(self, snapshot_id, category, version):
            return None

    ollama = FakeOllama([_question_plan(
        action="data_report", semantic_operation="sum", required_aggregates=["SUM"],
    )])
    connection = FakeConnection()
    result = DatabaseAssistant(
        ollama, "local-model", knowledge_store=EmptyKnowledgeStore(), snapshot_id=9,
    ).answer(connection, "مجموع مبلغ سفارش‌ها", _snapshot())

    assert result["data"]["validation"] == "profile_missing"
    assert result["data"]["scan_required"] is True
    assert connection.cursor_called is False
    assert len(ollama.messages) == 1


def test_question_planner_accepts_default_model_action():
    assistant = DatabaseAssistant(FakeOllama([]), "local-model")
    plan = assistant._plan_question(
        "show orders", "{}", _snapshot(), None, [], OpaqueCatalog(_snapshot()),
    )
    assert plan["action"] == "data_report"
    assert plan["confidence"] == 0.99


def test_question_planner_retries_once_when_ollama_returns_invalid_json():
    class RetryingOllama:
        def __init__(self):
            self.calls = 0

        def chat(self, model, messages, response_format=None, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return "not valid json"
            return _question_plan()

    ollama = RetryingOllama()
    assistant = DatabaseAssistant(ollama, "local-model")
    plan = assistant._plan_question(
        "show orders", "{}", _snapshot(), None, [], OpaqueCatalog(_snapshot()),
    )

    assert plan["action"] == "data_report"
    assert ollama.calls == 2


def test_assistant_generates_executes_and_summarizes_select():
    ollama = FakeOllama(['{"sql":"SELECT id FROM dbo.Orders","explanation":""}', "تعداد یک رکورد"])
    connection = FakeConnection()
    result = DatabaseAssistant(ollama, "local-model").answer(
        connection, "Orders id", _snapshot()
    )
    assert result["answer"] == "تعداد یک رکورد"
    assert result["data"]["rows"] == [{"id": 7}]
    assert result["provenance"]["sql"] == result["sql"]
    assert result["provenance"]["execution"]["row_count"] == 1
    assert result["claim_validation"]["valid"] is True
    assert result["provenance"]["tables"] == [
        {"database": None, "schema": "dbo", "table": "Orders"}
    ]
    assert connection.cursor_called is True
    assert connection.fake_cursor.closed is True


def test_assistant_blocks_aggregate_join_without_trusted_cardinality():
    ollama = FakeOllama([json.dumps({
        "sql": (
            "SELECT SUM(h.TotalAmount) AS Total "
            "FROM dbo.OrderHeader h "
            "JOIN dbo.OrderLine l ON l.OrderId = h.Id"
        ),
        "explanation": "sum header amount",
        "parameters": [],
    })])
    connection = FakeConnection()
    snapshot = {"catalog": {
        "objects": [
            {"schema_name": "dbo", "name": "OrderHeader", "type_desc": "USER_TABLE"},
            {"schema_name": "dbo", "name": "OrderLine", "type_desc": "USER_TABLE"},
        ],
        "columns": [
            {"schema_name": "dbo", "object_name": "OrderHeader", "column_name": "Id"},
            {"schema_name": "dbo", "object_name": "OrderHeader", "column_name": "TotalAmount"},
            {"schema_name": "dbo", "object_name": "OrderLine", "column_name": "OrderId"},
        ],
        "foreign_keys": [],
    }}

    ollama.opaque_catalog = OpaqueCatalog(snapshot)
    result = DatabaseAssistant(ollama, "local-model").answer(
        connection, "مجموع مبلغ سفارش‌ها", snapshot
    )

    assert result["sql"] is None
    assert result["data"]["validation"] == "unsafe_aggregate_join"
    assert result["data"]["execution_blocked"] is True
    assert connection.cursor_called is False


def test_assistant_blocks_unverified_aggregate_formula_before_execution():
    ollama = FakeOllama([json.dumps({
        "sql": "SELECT SUM(Amount * Quantity) AS Total FROM dbo.Orders",
        "explanation": "sum line values",
        "parameters": [],
    })])
    connection = FakeConnection()
    snapshot = _snapshot()
    snapshot["catalog"]["columns"].extend([
        {"schema_name": "dbo", "object_name": "Orders", "column_name": "Amount"},
        {"schema_name": "dbo", "object_name": "Orders", "column_name": "Quantity"},
    ])

    ollama.opaque_catalog = OpaqueCatalog(snapshot)
    result = DatabaseAssistant(ollama, "local-model").answer(
        connection, "مجموع مبلغ محاسبه‌شده سفارش‌ها", snapshot
    )

    assert result["sql"] is None
    assert result["data"]["validation"] == "unverified_business_formula"
    assert result["data"]["execution_blocked"] is True
    assert connection.cursor_called is False


def test_assistant_generates_schema_independent_scalar_select():
    ollama = FakeOllama([
        '{"sql":"SELECT 1 AS health_check","explanation":"constant scalar result"}',
        "مقدار health_check برابر ۱ است",
    ])
    connection = FakeConnection()
    connection.fake_cursor.description = [("health_check",)]
    connection.fake_cursor.rows = [(1,)]

    result = DatabaseAssistant(ollama, "local-model").answer(
        connection,
        "Return exactly one row with the integer value 1 in a column named health_check.",
        _snapshot(),
    )

    assert result["sql"] == "SELECT 1 AS health_check"
    assert result["data"]["rows"] == [{"health_check": 1}]
    assert connection.cursor_called is True
    assert "Database-independent scalar requests" in ollama.messages[1][0]["content"]


def test_assistant_refusal_runs_discovery_but_does_not_execute_without_evidence(monkeypatch):
    ollama = FakeOllama(['{"sql":null,"explanation":"Insufficient schema"}'])
    connection = FakeConnection()
    monkeypatch.setattr(
        DatabaseAssistant, "_discover_table_role",
        lambda self, conn, question, snapshot, question_plan=None: {
            "answer": "No validated candidates",
            "data": {"query_evidence": {"tables": []}},
        },
    )
    result = DatabaseAssistant(ollama, "local-model").answer(
        connection, "unknown object", _snapshot()
    )
    assert result["sql"] is None
    assert result["data"]["validation"] == "insufficient_discovery_evidence"
    assert connection.cursor_called is False


def test_assistant_replans_after_automatic_semantic_discovery(monkeypatch):
    ollama = FakeOllama([
        json.dumps({"sql": None, "explanation": "Insufficient schema information"}),
        json.dumps({
            "sql": "SELECT id FROM dbo.Orders",
            "explanation": "Read the validated order identifier",
            "parameters": [],
            "semantic_dictionary": {"intent": "list order identifiers"},
        }),
        "تعداد یک رکورد",
    ])
    connection = FakeConnection()
    monkeypatch.setattr(
        DatabaseAssistant, "_discover_table_role",
        lambda self, conn, question, snapshot, question_plan=None: {
            "answer": "A candidate table was validated",
            "data": {"query_evidence": {
                "tables": [{
                    "schema": "dbo", "table": "Orders",
                    "validation": "live_row_count_checked",
                    "columns": [{"column": "id", "data_type": "int"}],
                }],
                "relationship_evidence": [],
                "business_meaning_validated": False,
            }},
        },
    )

    result = DatabaseAssistant(ollama, "local-model").answer(
        connection, "شناسه سفارش‌ها را نشان بده", _snapshot()
    )

    assert result["sql"] == "SELECT id FROM dbo.Orders"
    assert result["data"]["rows"] == [{"id": 7}]
    assert len(ollama.messages) == 4
    assert "Read-only semantic discovery evidence" in ollama.messages[2][1]["content"]


def test_assistant_rejects_model_generated_mutation():
    ollama = FakeOllama(['{"sql":"DELETE FROM dbo.Orders","explanation":"bad"}'])
    connection = FakeConnection()
    with pytest.raises(AssistantError):
        DatabaseAssistant(ollama, "local-model").answer(
            connection, "delete orders", _snapshot()
        )
    assert connection.cursor_called is False



def test_question_plan_can_select_semantic_discovery_without_phrase_matching():
    from app.services.question_planner import parse_question_plan

    plan = parse_question_plan(json.loads(_question_plan(
        action="semantic_discovery", semantic_operation="lookup",
    )))
    assert plan["action"] == "semantic_discovery"
    assert plan["semantic_operation"] == "lookup"


def test_discovery_resolves_anonymous_model_table_id_after_analysis():
    profile = {
        "table_identity_map": {"T00003": {"schema": "hidden", "table": "x_17"}},
        "truncated": False,
        "failed_table_count": 0,
    }
    answer = DatabaseAssistant._format_discovery_answer(
        {"role": "sales_transaction", "tables": [
            {"table_id": "T00003", "reason": "date and monetary measures with linked details",
             "confidence": "medium"}
        ]},
        profile,
    )
    assert "[hidden].[x_17]" in answer
    assert "date and monetary measures" in answer


def test_assistant_replaces_summary_with_unsupported_numeric_claims():
    ollama = FakeOllama([
        '{"sql":"SELECT id FROM dbo.Orders","explanation":""}',
        "مجموع فروش 999 است",
    ])
    result = DatabaseAssistant(ollama, "local-model").answer(
        FakeConnection(), "Orders id", _snapshot()
    )

    assert result["claim_validation"]["valid"] is False
    assert result["claim_validation"]["unsupported"] == ["999"]
    assert result["answer"] == "پرس‌وجوی SQL اجرا شد و 1 ردیف برگرداند."


@pytest.mark.parametrize("sql", [
    "SELECT secret FROM dbo.Orders",
    "SELECT id FROM dbo.FakeOrders",
])
def test_assistant_runs_semantic_investigation_after_unknown_catalog_reference(
    sql, monkeypatch
):
    ollama = FakeOllama([
        json.dumps({"sql": sql, "explanation": ""}),
    ])
    connection = FakeConnection()
    investigation_calls = []

    def investigate(connection_arg, question, snapshot, question_plan=None):
        investigation_calls.append(question)
        return {
            "data": {"query_evidence": {"tables": []}},
            "answer": "No validated table candidate.",
        }

    monkeypatch.setattr(
        DatabaseAssistant, "_discover_table_role", staticmethod(investigate)
    )
    result = DatabaseAssistant(ollama, "local-model").answer(
        connection, "show me order data", _snapshot()
    )

    assert result["sql"] is None
    assert result["data"]["validation"] == (
        "catalog_reference_rejected_after_semantic_investigation"
    )
    assert investigation_calls == ["show me order data"]
    assert "بررسی داده‌محور" in result["answer"]
    assert connection.cursor_called is False


def test_assistant_replans_with_live_discovery_evidence_after_catalog_rejection(
    monkeypatch
):
    ollama = FakeOllama([
        json.dumps({"sql": "SELECT secret FROM dbo.Missing", "explanation": ""}),
        json.dumps({
            "sql": "SELECT id FROM dbo.Orders",
            "explanation": "The validated catalog candidate supports this query.",
            "parameters": [],
        }),
        "گزارش آماده شد.",
    ])
    investigation_calls = []

    def investigate(connection_arg, question, snapshot, question_plan=None):
        investigation_calls.append(question)
        return {
            "data": {
                "query_evidence": {
                    "tables": [{
                        "schema": "dbo", "table": "Orders",
                        "columns": [{"column": "id", "data_type": "int"}],
                        "validation": "live_row_count_checked",
                    }],
                },
            },
            "answer": "Validated candidate.",
        }

    monkeypatch.setattr(
        DatabaseAssistant, "_discover_table_role", staticmethod(investigate)
    )
    result = DatabaseAssistant(ollama, "local-model").answer(
        FakeConnection(), "show me order data", _snapshot()
    )

    assert result["sql"] == "SELECT id FROM dbo.Orders"
    assert investigation_calls == ["show me order data"]
    assert len(ollama.messages) == 4


def test_discovery_answer_exposes_bilingual_evidence_linked_glossary():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "dbo", "table": "invoice_header"},
        },
    }
    analysis = {
        "role": "sales",
        "tables": [{
            "table_id": "T1", "reason": "invoice evidence", "confidence": "medium",
        }],
        "business_concept_evidence": {"concepts": {"sales": [{
            "table_id": "T1", "confidence": "medium",
        }]}},
        "business_glossary": {"entries": [{
            "concept": "sales",
            "terms": {"fa": ["فروش", "فاکتور"], "en": ["sales", "invoice"]},
            "objects": [{"schema": "dbo", "table": "invoice_header"}],
        }]},
    }

    answer = DatabaseAssistant._format_discovery_answer(analysis, profile)

    assert "واژه‌نامه موقت «sales»" in answer
    assert "فرضیه مفهومی «sales»" in answer
    assert "واژه‌نامه موقت «فروش»" not in answer
    assert "فاکتور" in answer
    assert "invoice" in answer
    assert "[dbo].[invoice_header]" in answer


def test_discovery_answer_labels_document_lifecycle_as_unverified():
    analysis = {
        "tables": [],
        "business_concept_evidence": {
            "concepts": {},
            "document_lifecycle": {"candidates": [{
                "schema": "sales",
                "table": "SalesDocument",
                "status_columns": ["DocumentStatus"],
                "date_columns": ["CreatedDate"],
            }]},
        },
    }

    answer = DatabaseAssistant._format_discovery_answer(analysis, {"table_identity_map": {}})

    assert "چرخه عمر سند" in answer
    assert "[sales].[SalesDocument]" in answer
    assert "فرضیه تأییدنشده" in answer



def test_discovery_runs_read_only_business_concept_validation():
    class AggregateCursor:
        def __init__(self):
            self.sql = None
            self.closed = False

        def execute(self, sql):
            self.sql = sql

        def fetchone(self):
            return (5, 5, 4)

        def close(self):
            self.closed = True

    class AggregateConnection:
        def __init__(self):
            self.value = AggregateCursor()
            self.timeout = None

        def cursor(self):
            return self.value

    profile = {
        "table_identity_map": {"T1": {"schema": "dbo", "table": "SalesHeader"}},
        "tables": [{
            "table_id": "T1", "schema": "dbo", "table": "SalesHeader",
            "semantic_tokens": ["sales"], "relationship_count": 0,
            "columns": [
                {"column": "DocumentDate", "semantic_roles": ["date"]},
                {"column": "NetAmount", "semantic_roles": ["amount"]},
            ],
        }],
    }
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "dbo", "table_name": "SalesHeader"}],
        "columns": [
            {"schema_name": "dbo", "object_name": "SalesHeader", "column_name": "DocumentDate"},
            {"schema_name": "dbo", "object_name": "SalesHeader", "column_name": "NetAmount"},
        ],
        "foreign_keys": [],
    }}
    connection = AggregateConnection()

    analysis = DatabaseAssistant._attach_relationship_evidence(
        {"tables": [{"table_id": "T1"}]}, profile, snapshot, connection, 13,
    )

    # Legacy role labels and recognizable object names must not manufacture
    # a business concept or trigger validation when no data-derived candidate
    # exists. Names and role labels are deliberately treated as opaque.
    assert analysis["business_concept_validation"]["results"] == []
    assert connection.value.sql is None
    assert connection.value.closed is False



def test_model_selected_catalog_listing_uses_saved_snapshot():
    from app.services.catalog_query import execute_catalog_query

    snapshot = {"catalog": {"table_details": [
        {"schema_name": "z_schema", "table_name": "ZTable"},
        {"schema_name": "dbo", "table_name": "TableB"},
        {"schema_name": "dbo", "table_name": "TableA"},
    ]}}
    result = execute_catalog_query(
        {"collection": "tables", "operation": "list", "filters": {}, "limit": 20},
        snapshot,
    )
    assert result["data"]["returned_count"] == 3
    assert [item["table_name"] for item in result["data"]["rows"]] == [
        "ZTable", "TableB", "TableA",
    ]
    assert result["data"]["source"] == "saved_database_catalog"


def test_model_selected_catalog_listing_caps_requested_limit():
    from app.services.catalog_query import execute_catalog_query

    snapshot = {"catalog": {"table_details": [
        {"schema_name": "dbo", "table_name": f"T{i:03d}"} for i in range(1, 31)
    ]}}
    result = execute_catalog_query(
        {"collection": "tables", "operation": "list", "filters": {}, "limit": 500},
        snapshot,
    )
    assert result["data"]["returned_count"] == 30
    assert result["data"]["rows"][0]["table_name"] == "T001"
    assert result["data"]["rows"][-1]["table_name"] == "T030"


def test_model_selected_aggregate_requires_sql_aggregate_and_grouping():
    plan = {"semantic_operation": "sum", "required_aggregates": ["SUM"]}
    with pytest.raises(AssistantError, match="SUM"):
        DatabaseAssistant._validate_report_semantics(
            plan, {"operation": "sum"}, "SELECT TOP 500 Amount FROM dbo.T1"
        )

    grouped_plan = {
        "semantic_operation": "grouped_sum", "required_aggregates": ["SUM"],
    }
    with pytest.raises(AssistantError, match="GROUP BY"):
        DatabaseAssistant._validate_report_semantics(
            grouped_plan, {"operation": "grouped_sum"},
            "SELECT SUM(Amount) AS Total FROM dbo.T1",
        )
    DatabaseAssistant._validate_report_semantics(
        grouped_plan, {"operation": "grouped_sum"},
        "SELECT MONTH(DocumentDate) AS Month, SUM(Amount) AS Total "
        "FROM dbo.T1 GROUP BY MONTH(DocumentDate)",
    )


def test_model_selected_aggregate_requires_all_requested_functions():
    plan = {
        "semantic_operation": "comparison",
        "required_aggregates": ["COUNT", "SUM"],
    }
    with pytest.raises(AssistantError, match="COUNT"):
        DatabaseAssistant._validate_report_semantics(
            plan, {"operation": "comparison"},
            "SELECT SUM(Amount) AS Total FROM dbo.T1",
        )
    DatabaseAssistant._validate_report_semantics(
        plan, {"operation": "comparison"},
        "SELECT COUNT(*) AS Orders, SUM(Amount) AS Total FROM dbo.T1",
    )


def test_model_selected_detail_report_is_not_forced_to_use_aggregate_sql():
    DatabaseAssistant._validate_report_semantics(
        {"semantic_operation": "list", "required_aggregates": []},
        {"operation": "list"},
        "SELECT InvoiceNo, DocumentDate FROM dbo.T1",
    )


def test_resolve_persian_calendar_dates_to_gregorian_iso():
    from app.services.assistant import resolve_persian_dates

    assert resolve_persian_dates("گزارش از ۱۴۰۵/۰۷/۲۹ تا 1405-07-30") == [
        {"jalali": "1405/07/29", "gregorian": "2026-10-21"},
        {"jalali": "1405/07/30", "gregorian": "2026-10-22"},
    ]


def test_resolve_named_persian_month_to_half_open_gregorian_range():
    from app.services.assistant import resolve_persian_month_ranges

    assert resolve_persian_month_ranges("گزارش برای مهر ۱۴۰۵") == [
        {
            "jalali_month": "1405/07",
            "month_name": "مهر",
            "gregorian_start": "2026-09-23",
            "gregorian_end_exclusive": "2026-10-23",
            "boundary_semantics": "start_inclusive_end_exclusive",
        }
    ]


def test_resolve_named_persian_month_in_both_word_orders_and_zwnj_forms():
    from app.services.assistant import resolve_persian_month_ranges

    assert resolve_persian_month_ranges("آبان‌ماه ۱۴۰۵") == [
        {
            "jalali_month": "1405/08",
            "month_name": "آبان",
            "gregorian_start": "2026-10-23",
            "gregorian_end_exclusive": "2026-11-22",
            "boundary_semantics": "start_inclusive_end_exclusive",
        }
    ]
    assert resolve_persian_month_ranges("ماه آبان 1405") == [
        {
            "jalali_month": "1405/08",
            "month_name": "آبان",
            "gregorian_start": "2026-10-23",
            "gregorian_end_exclusive": "2026-11-22",
            "boundary_semantics": "start_inclusive_end_exclusive",
        }
    ]


def test_resolve_persian_dates_ignores_invalid_calendar_dates():
    from app.services.assistant import resolve_persian_dates

    assert resolve_persian_dates("تاریخ 1405/13/01 و 1405/12/30") == []


def test_sql_parameter_validation_requires_exact_placeholder_count():
    from app.services.assistant import AssistantError

    sql = "SELECT id FROM dbo.Items WHERE created_at >= ? AND created_at < ?"
    assert DatabaseAssistant._validate_query_parameters(
        sql, ["2026-10-21", "2026-10-22"]
    ) == ["2026-10-21", "2026-10-22"]

    with pytest.raises(AssistantError, match="تعداد پارامترها"):
        DatabaseAssistant._validate_query_parameters(sql, ["2026-10-21"])

    with pytest.raises(AssistantError, match="نوع"):
        DatabaseAssistant._validate_query_parameters(
            "SELECT id FROM dbo.Items WHERE id = ?", [{"unsafe": "value"}]
        )


def test_sql_parameter_validation_rejects_unbound_values():
    from app.services.assistant import AssistantError

    with pytest.raises(AssistantError, match="تعداد پارامترها"):
        DatabaseAssistant._validate_query_parameters(
            "SELECT id FROM dbo.Items", ["unexpected"]
        )


def test_semantic_memory_prompt_context_is_compact_and_user_confirmed(tmp_path):
    from app.knowledge import KnowledgeStore

    source = {"host": "sql01", "port": 1433, "database": "Reporting"}
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    store.save_semantic_correction(
        source, "table", "[dbo].[T041]", "sales_header", "x" * 500
    )
    assistant = DatabaseAssistant(object(), "qwen3:8b", knowledge_store=store)

    context = assistant._semantic_memory_context(source)

    assert context == [{
        "object_type": "table",
        "object_key": "[dbo].[T041]",
        "confirmed_role": "sales_header",
        "note": "x" * 300,
        "status": "user_confirmed",
    }]


def test_semantic_discovery_candidate_budget_scales_with_database_size():
    assert DatabaseAssistant._discovery_candidate_limit({"total_table_count": 1}) == 12
    assert DatabaseAssistant._discovery_candidate_limit({"total_table_count": 500}) == 18
    assert DatabaseAssistant._discovery_candidate_limit({"total_table_count": 10000}) == 32


def test_profile_table_ranking_is_independent_of_question_words_and_uses_structural_evidence():
    profile = {
        "tables": [
            {"table_id": "T_OPAQUE_A", "table": "X_17", "relationship_count": 1,
             "sampled_rows": 8, "columns": [
                 {"column": "A1", "data_type": "datetime2", "sample_non_null_count": 8},
                 {"column": "B7", "data_type": "decimal", "sample_non_null_count": 8,
                  "sample_distinct_count": 8, "sample_distinct_ratio": 1.0},
                 {"column": "C3", "data_type": "nvarchar", "sample_non_null_count": 8}]},
            {"table_id": "T_OPAQUE_B", "table": "Y_29", "relationship_count": 0,
             "sampled_rows": 8, "semantic_tokens": ["profit", "sales"],
             "columns": [{"column": "D4", "data_type": "nvarchar", "sample_non_null_count": 8}]},
        ],
        "data_relationships": {"relationships": []},
    }
    first = DatabaseAssistant._rank_profile_tables(profile, "سود و زیان چطور محاسبه می‌شود؟")
    second = DatabaseAssistant._rank_profile_tables(profile, "completely different wording")
    assert [item["table_id"] for item in first] == [item["table_id"] for item in second]
    assert first[0]["table_id"] == "T_OPAQUE_A"
    assert first[0]["retrieval_method"] == "structural_profile_and_relationship_graph"


def test_profile_table_ranking_ignores_all_object_name_terms():
    profile = {
        "tables": [
            {"table_id": "T_INVOICE", "table": "X17",
             "semantic_tokens": ["invoice"], "relationship_count": 0,
             "sampled_rows": 8, "columns": [
                 {"column": "A1", "data_type": "datetime2", "sample_non_null_count": 8},
                 {"column": "B7", "data_type": "decimal", "sample_non_null_count": 8},
             ]},
            {"table_id": "T_OTHER", "table": "Y29",
             "semantic_tokens": ["archive"], "relationship_count": 0,
             "sampled_rows": 8, "columns": [
                 {"column": "C3", "data_type": "datetime2", "sample_non_null_count": 8},
                 {"column": "D4", "data_type": "decimal", "sample_non_null_count": 8},
             ]},
        ],
        "data_relationships": {"relationships": []},
    }

    matched = DatabaseAssistant._rank_profile_tables(profile, "invoice", limit=2)
    unmatched = DatabaseAssistant._rank_profile_tables(profile, "unrelated wording", limit=2)

    assert [item["table_id"] for item in matched] == [item["table_id"] for item in unmatched]
    assert all("optional_exact_name_matches" not in item["retrieval_evidence"]
               for item in matched)
    assert all("optional_exact_name_score" not in item["retrieval_evidence"]
               for item in matched)


def test_profile_table_ranking_includes_connected_tables_for_semantic_join_reasoning():
    profile = {
        "tables": [
            {"table_id": "HEADER", "table": "X1", "relationship_count": 0,
             "sampled_rows": 8, "columns": [
                 {"column": "A", "data_type": "datetime2"},
                 {"column": "B", "data_type": "decimal"}]},
            {"table_id": "DETAIL", "table": "Y2", "relationship_count": 0,
             "sampled_rows": 8, "columns": [
                 {"column": "C", "data_type": "int"},
                 {"column": "D", "data_type": "decimal"}]},
        ],
        "data_relationships": {"relationships": [
            {"from_table_id": "HEADER", "to_table_id": "DETAIL"}]},
    }
    ranked = DatabaseAssistant._rank_profile_tables(profile, "arbitrary natural language")
    assert {item["table_id"] for item in ranked} == {"HEADER", "DETAIL"}
    assert all(item["retrieval_method"] == "structural_profile_and_relationship_graph"
               for item in ranked)


def test_metadata_question_uses_model_selected_catalog_query():
    ollama = FakeOllama([_question_plan(
        action="catalog_query",
        semantic_operation="count",
        catalog_request={
            "collection": "tables", "operation": "count",
            "filters": {}, "limit": 20,
        },
    )])
    result = DatabaseAssistant(ollama, "local-model").answer(
        FakeConnection(), "تعداد جدول‌های دیتابیس چندتاست؟", _snapshot()
    )
    assert result["data"]["catalog_query"]["count"] == 1
    assert result["data"]["status"] == "completed"
    assert result["sql"] is None


def test_rejected_catalog_reference_is_saved_as_unresolved_intent(tmp_path, monkeypatch):
    from app.knowledge.store import KnowledgeStore

    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot(_snapshot())
    from app.analysis.data_profiler import DataProfiler
    store.save_cached_analysis(snapshot_id, "table_profile", DataProfiler.VERSION, {
        "profile_scope": "full_catalog",
        "truncated": False,
        "table_truncated": False,
        "budget_exhausted": False,
        "failed_table_count": 0,
        "profiled_table_count": 1,
        "indexed_table_count": 1,
        "total_table_count": 1,
        "tables": [{
            "table_id": "T00001", "schema": "dbo", "table": "Report",
            "columns": [],
        }],
        "data_relationships": {"relationships": []},
    })
    assistant = DatabaseAssistant(
        FakeOllama([json.dumps({
            "sql": "SELECT secret FROM dbo.Missing",
            "explanation": "unsupported",
            "semantic_dictionary": {
                "intent": "inspect an opaque measure",
                "concepts": ["derived measure"],
                "operation": "formula_analysis",
            },
        })]),
        "local-model", knowledge_store=store, snapshot_id=snapshot_id,
    )
    monkeypatch.setattr(
        DatabaseAssistant, "_discover_table_role",
        staticmethod(lambda *args, **kwargs: {
            "data": {"query_evidence": {"tables": []}},
            "answer": "No validated candidate.",
        }),
    )

    result = assistant.answer(
        FakeConnection(), "Explain this measure", _snapshot()
    )

    entry = store.get_cached_analysis(snapshot_id, "question_dictionary", "recent")[0]
    assert result["sql"] is None
    assert entry["intent"] == "inspect an opaque measure"
    assert entry["operation"] == "formula_analysis"
    assert entry["tables"] == []
    assert entry["evidence_status"] == "insufficient_evidence"


def test_failed_ollama_intent_analysis_still_creates_unresolved_dictionary(tmp_path):
    from app.knowledge.store import KnowledgeStore

    class BrokenOllama:
        def chat(self, model, messages, response_format=None, **kwargs):
            raise ValueError("model unavailable")

    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot(_snapshot())
    assistant = DatabaseAssistant(
        BrokenOllama(), "local-model",
        knowledge_store=store, snapshot_id=snapshot_id,
    )

    result = assistant.answer(
        FakeConnection(), "Explain an unknown metric", _snapshot()
    )

    entry = store.get_cached_analysis(snapshot_id, "question_dictionary", "recent")[0]
    assert result["data"]["validation"] == "question_planning_failed"
    assert result["sql"] is None
    assert entry["operation"] == "question_planning"
    assert entry["evidence_status"] == "insufficient_evidence"
    assert entry["tables"] == []


def test_unresolved_retry_does_not_downgrade_previously_validated_dictionary(tmp_path):
    from app.knowledge.store import KnowledgeStore
    from app.analysis.question_dictionary import build_question_dictionary

    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot(_snapshot())
    assistant = DatabaseAssistant(
        FakeOllama([]), "local-model",
        knowledge_store=store, snapshot_id=snapshot_id,
    )
    validated = build_question_dictionary(
        "Explain order identifiers",
        "SELECT id FROM dbo.Orders",
        {"intent": "inspect order identifiers"},
        snapshot_id=snapshot_id,
    )

    assistant._persist_question_dictionary_entry(validated)
    retained = assistant._save_unresolved_dictionary(
        "Explain order identifiers",
        {"intent": "unresolved retry"},
    )

    assert retained["evidence_status"] == "query_references_validated_against_snapshot"
    saved = store.get_cached_analysis(snapshot_id, "question_dictionary", "recent")
    assert saved[0]["tables"] == ["dbo.Orders"]

def test_ordinary_planning_receives_only_relevant_static_module_formula_evidence():
    profile_candidates = [
        {"schema": "dbo", "table": "X123"},
        {"schema": "dbo", "table": "OrderRows"},
    ]
    snapshot = {
        "module_analysis": {
            "modules": [
                {
                    "schema": "reporting",
                    "name": "vw_metric",
                    "type_desc": "VIEW",
                    "parse_status": "parsed",
                    "tables": [{"schema": "dbo", "name": "X123"}],
                    "columns": [{"schema": "dbo", "table": "X123", "name": "A1"}],
                    "functions": ["SUM"],
                    "projections": [{
                        "alias": "metric_total",
                        "expression": "SUM(X123.A1) AS metric_total",
                        "expression_facts": {
                            "referenced_columns": ["A1"],
                            "arithmetic_operators": ["subtract"],
                            "business_meaning_validated": False,
                        },
                    }],
                },
                {
                    "schema": "reporting",
                    "name": "vw_unrelated",
                    "type_desc": "VIEW",
                    "parse_status": "parsed",
                    "tables": [{"schema": "audit", "name": "Events"}],
                    "projections": [],
                },
            ],
        },
        "module_live_validation": {
            "results": [{
                "schema": "reporting", "name": "vw_metric",
                "status": "validated", "method": "read_only_select_top_zero",
            }],
        },
    }

    evidence = DatabaseAssistant._relevant_static_module_evidence(
        profile_candidates, snapshot
    )

    assert evidence["module_count"] == 1
    assert evidence["modules"][0]["name"] == "vw_metric"
    assert evidence["modules"][0]["projections"][0]["alias"] == "metric_total"
    assert evidence["modules"][0]["live_validation"]["status"] == "validated"
    assert evidence["modules"][0]["evidence_status"] == (
        "live_binding_check_is_not_business_semantic_validation"
    )
    assert evidence["limitations"]


def test_ordinary_planning_does_not_guess_schema_for_ambiguous_module_reference():
    candidates = [
        {"schema": "dbo", "table": "X123"},
        {"schema": "audit", "table": "X123"},
    ]
    snapshot = {
        "module_analysis": {
            "modules": [{
                "schema": "reporting",
                "name": "vw_ambiguous",
                "parse_status": "parsed",
                "tables": [{"schema": "", "name": "X123"}],
            }],
        },
    }

    evidence = DatabaseAssistant._relevant_static_module_evidence(
        candidates, snapshot
    )

    assert evidence["module_count"] == 0


def test_discovery_query_evidence_includes_relevant_static_sql_module_logic():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "dbo", "table": "X123"},
            "T2": {"schema": "dbo", "table": "UNRELATED"},
        },
        "tables": [
            {"table_id": "T1", "columns": [{"column": "A1", "data_type": "decimal"}]},
            {"table_id": "T2", "columns": [{"column": "B2", "data_type": "int"}]},
        ],
        "data_relationships": {"relationships": []},
    }
    analysis = {
        "tables": [{
            "table_id": "T1",
            "validation": "live_row_count_checked",
            "evidence": {"row_count": 12},
        }],
        "role": "unverified_measure_candidate",
    }
    snapshot = {
        "catalog": {"foreign_keys": []},
        "module_live_validation": {
            "results": [{
                "schema": "dbo", "name": "vw_metric",
                "status": "validated", "method": "read_only_select_top_zero",
            }],
        },
        "module_analysis": {
            "modules": [
                {
                    "schema": "dbo",
                    "name": "vw_metric",
                    "type_desc": "VIEW",
                    "definition_status": "visible",
                    "parse_status": "parsed",
                    "statement_count": 1,
                    "select_count": 1,
                    "join_count": 0,
                    "tables": [{"schema": "", "name": "X123"}],
                    "columns": [{"schema": "dbo", "table": "X123", "name": "A1"}],
                    "functions": ["SUM"],
                    "projections": [{
                        "alias": "metric_total",
                        "expression": "SUM(X123.A1) AS metric_total",
                    }],
                    "catalog_dependencies": [],
                },
                {
                    "schema": "dbo",
                    "name": "vw_unrelated",
                    "type_desc": "VIEW",
                    "parse_status": "parsed",
                    "tables": [{"schema": "dbo", "name": "UNRELATED"}],
                    "projections": [],
                },
            ],
            "limitations": ["Static analysis is not runtime validation."],
        },
    }

    evidence = DatabaseAssistant._build_discovery_query_evidence(
        analysis, profile, snapshot
    )

    assert evidence["module_logic_evidence_count"] == 1
    module = evidence["module_logic_evidence"][0]
    assert module["name"] == "vw_metric"
    assert module["functions"] == ["SUM"]
    assert module["projections"][0]["expression"] == "SUM(X123.A1) AS metric_total"
    assert module["live_validation"]["status"] == "validated"
    assert module["evidence_status"] == "live_binding_check_is_not_business_semantic_validation"
    assert evidence["business_meaning_validated"] is False

def test_discovery_query_evidence_does_not_guess_schema_for_ambiguous_unqualified_module_reference():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "dbo", "table": "X123"},
            "T2": {"schema": "audit", "table": "X123"},
        },
        "tables": [
            {"table_id": "T1", "columns": []},
            {"table_id": "T2", "columns": []},
        ],
        "data_relationships": {"relationships": []},
    }
    analysis = {
        "tables": [
            {"table_id": table_id, "validation": "live_row_count_checked"}
            for table_id in ("T1", "T2")
        ],
    }
    snapshot = {
        "catalog": {"foreign_keys": []},
        "module_analysis": {
            "modules": [{
                "schema": "reporting",
                "name": "vw_ambiguous",
                "parse_status": "parsed",
                "tables": [{"schema": "", "name": "X123"}],
                "catalog_dependencies": [],
            }],
            "limitations": [],
        },
    }

    evidence = DatabaseAssistant._build_discovery_query_evidence(
        analysis, profile, snapshot
    )

    assert evidence["module_logic_evidence_count"] == 0




def test_discovery_runs_live_aggregate_validation_for_selected_concept_hypotheses(monkeypatch):
    from app.analysis import business_concept_validator

    calls = []

    def fake_validate(connection, evidence, profile, snapshot, timeout=30, max_candidates=50):
        calls.append((evidence, timeout, max_candidates))
        return {
            "method": "business_concept_read_only_aggregate_validation_v1",
            "candidate_count": 1,
            "validated_concept_count": 0,
            "results": [{
                "concept": "sales",
                "table_id": "T1",
                "schema": "dbo",
                "table": "X1",
                "status": "live_sql_verified",
                "row_count": 42,
                "column_evidence": [{"role": "amount", "column": "A1", "nonnull_count": 40}],
                "validation_scope": "aggregate_row_presence_and_column_coverage_only",
                "validated": False,
            }],
            "raw_values_disclosed": False,
        }

    monkeypatch.setattr(
        business_concept_validator, "validate_business_concept_candidates", fake_validate
    )
    analysis = {
        "tables": [{
            "table_id": "T1", "validation": "live_row_count_checked",
        }],
        "business_concept_evidence": {
            "hypotheses": [
                {"concept": "sales", "table_id": "T1", "validated": False,
                 "validation_plan": {"checks": [{"column_id": "T1:C0001",
                     "metric": "mean", "operator": "gte", "value": 2}]}},
                {"concept": "sales", "table_id": "T2", "validated": False},
            ],
        },
    }

    result = DatabaseAssistant._validate_business_concept_hypotheses(
        object(), analysis,
        {"tables": [], "table_identity_map": {}},
        {"catalog": {}},
        timeout=17,
    )

    assert calls == [({"concepts": {"sales": [{"table_id": "T1", "column_ids": [],
        "validation_plan": {"checks": [{"column_id": "T1:C0001", "metric": "mean",
            "operator": "gte", "value": 2}]}}]}}, 17, 50)]
    assert result["business_concept_live_validation"]["candidate_count"] == 1
    assert result["business_concept_live_validation"]["validated_concept_count"] == 0
    assert result["business_concept_evidence"]["hypotheses"][0]["live_data_validation"] == {
        "status": "live_sql_verified",
        "row_count": 42,
        "column_evidence": [{"role": "amount", "column": "A1", "nonnull_count": 40}],
        "hypothesis_test_status": None,
        "supporting_evidence": [],
        "contradicting_evidence": [],
        "unresolved_checks": [],
        "validation_scope": "aggregate_row_presence_and_column_coverage_only",
        "validated_business_meaning": False,
    }
    assert "live_data_validation" not in result["business_concept_evidence"]["hypotheses"][1]


def test_discovery_query_evidence_exposes_live_concept_coverage_without_claiming_meaning():
    profile = {
        "table_identity_map": {"T1": {"schema": "dbo", "table": "X1"}},
        "tables": [{"table_id": "T1", "columns": []}],
        "data_relationships": {"relationships": []},
    }
    analysis = {
        "tables": [{
            "table_id": "T1", "validation": "live_row_count_checked",
            "evidence": {"row_count": 42},
        }],
        "business_concept_live_validation": {
            "method": "business_concept_read_only_aggregate_validation_v1",
            "results": [{
                "concept": "sales", "table_id": "T1", "status": "live_sql_verified",
                "row_count": 42, "validated": False,
                "hypothesis_test_status": "mixed_evidence",
                "supporting_evidence": [{"status": "supported"}],
                "contradicting_evidence": [{"status": "contradicted"}],
                "validation_plan_check_count": 2,
                "validation_scope": "generic_statistical_constraints_only_not_semantic_truth",
            }],
        },
    }

    evidence = DatabaseAssistant._build_discovery_query_evidence(
        analysis, profile, {"catalog": {"foreign_keys": []}}
    )

    assert evidence["business_concept_live_validation"]["results"] == [{
        "concept": "sales", "table_id": "T1", "status": "live_sql_verified",
        "row_count": 42, "hypothesis_test_status": "mixed_evidence",
        "supporting_evidence": [{"status": "supported"}],
        "contradicting_evidence": [{"status": "contradicted"}],
        "validation_plan_check_count": 2,
        "validation_scope": "generic_statistical_constraints_only_not_semantic_truth",
        "validated": False,
    }]
    assert evidence["business_concept_live_validation"]["business_meaning_validated"] is False



def test_discovery_continues_when_supplemental_concept_validation_cannot_start(monkeypatch):
    from app.analysis import business_concept_validator

    def broken_validate(*args, **kwargs):
        raise RuntimeError("private database diagnostic")

    monkeypatch.setattr(
        business_concept_validator, "validate_business_concept_candidates", broken_validate
    )
    analysis = {
        "tables": [{
            "table_id": "T1", "validation": "live_row_count_checked",
        }],
        "business_concept_evidence": {
            "hypotheses": [{"concept": "sales", "table_id": "T1"}],
        },
    }

    result = DatabaseAssistant._validate_business_concept_hypotheses(
        object(), analysis,
        {"tables": [], "table_identity_map": {}},
        {"catalog": {}},
    )

    assert result["business_concept_live_validation"]["status"] == "validation_unavailable"
    assert result["business_concept_live_validation"]["error_type"] == "RuntimeError"
    assert "private database diagnostic" not in str(result)



def test_discovery_query_evidence_preserves_sampled_join_cardinality():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "dbo", "table": "X1"},
            "T2": {"schema": "dbo", "table": "X2"},
        },
        "tables": [
            {"table_id": "T1", "columns": []},
            {"table_id": "T2", "columns": []},
        ],
        "data_relationships": {
            "relationships": [{
                "from_table_id": "T1",
                "to_table_id": "T2",
                "from_table": {"schema": "dbo", "table": "X1", "column": "A1"},
                "to_table": {"schema": "dbo", "table": "X2", "column": "B7"},
                "verified": True,
                "validation_status": "validated_read_only_join",
                "validation": {
                    "target_row_multiplication_detected": True,
                    "sampled_join_shape": "one_to_many",
                    "cardinality_scope": "sampled_source_values_only",
                    "join_cardinality": {
                        "matched_row_pairs": 17,
                        "source_distinct_values": 8,
                        "target_distinct_values": 8,
                        "max_target_rows_per_value": 4,
                    },
                },
            }],
        },
    }
    analysis = {
        "tables": [
            {"table_id": "T1", "validation": "live_row_count_checked"},
            {"table_id": "T2", "validation": "live_row_count_checked"},
        ],
    }

    evidence = DatabaseAssistant._build_discovery_query_evidence(
        analysis, profile, {"catalog": {"foreign_keys": []}}
    )

    sampled = evidence["sampled_relationship_hypotheses"][0]
    assert sampled["validation"]["target_row_multiplication_detected"] is True
    assert sampled["validation"]["sampled_join_shape"] == "one_to_many"
    assert sampled["validation"]["join_cardinality"]["max_target_rows_per_value"] == 4

def test_discovery_query_evidence_preserves_sql_server_foreign_key_identity():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "dbo", "table": "OrderLine"},
            "T2": {"schema": "dbo", "table": "OrderHeader"},
        },
        "tables": [
            {"table_id": "T1", "columns": []},
            {"table_id": "T2", "columns": []},
        ],
    }
    snapshot = {"catalog": {"foreign_keys": [{
        "parent_schema": "dbo",
        "parent_table": "OrderLine",
        "parent_column": "OrderId",
        "referenced_schema": "dbo",
        "referenced_table": "OrderHeader",
        "referenced_column": "Id",
        "foreign_key_name": "FK_OrderLine_OrderHeader",
        "constraint_column_id": 1,
        "is_disabled": False,
        "is_not_trusted": False,
    }]}}
    analysis = {"tables": [{"table_id": "T1", "validation": "live_row_count_checked"}]}

    evidence = DatabaseAssistant._build_discovery_query_evidence(
        analysis, profile, snapshot
    )

    assert evidence["declared_foreign_keys"] == [{
        "parent_schema": "dbo",
        "parent_table": "OrderLine",
        "parent_column": "OrderId",
        "referenced_schema": "dbo",
        "referenced_table": "OrderHeader",
        "referenced_column": "Id",
        "foreign_key_name": "FK_OrderLine_OrderHeader",
        "constraint_column_id": 1,
        "is_disabled": False,
        "is_not_trusted": False,
    }]



def test_assistant_executes_exact_user_confirmed_formula_for_current_database(tmp_path):
    from app.analysis.formula_registry import formula_fingerprint
    from app.knowledge.store import KnowledgeStore

    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    snapshot = _snapshot()
    snapshot["source"] = source
    snapshot["catalog"]["columns"].extend([
        {"schema_name": "dbo", "object_name": "Orders", "column_name": "Amount"},
        {"schema_name": "dbo", "object_name": "Orders", "column_name": "Quantity"},
    ])
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    store.save_business_formula(
        source, formula_fingerprint(snapshot), "dbo", "Orders", "line_total",
        "[Amount] * [Quantity]", ["Amount", "Quantity"],
    )
    ollama = FakeOllama([
        json.dumps({
            "sql": "SELECT SUM(Amount * Quantity) AS Total FROM dbo.Orders",
            "explanation": "sum confirmed line total",
            "parameters": [],
        }),
        "جمع مبلغ ردیف‌ها",
    ])
    connection = FakeConnection()

    ollama.opaque_catalog = OpaqueCatalog(snapshot)
    result = DatabaseAssistant(
        ollama, "local-model", knowledge_store=store
    ).answer(connection, "مجموع مبلغ محاسبه‌شده سفارش‌ها", snapshot)

    assert result["sql"] == "SELECT SUM(Amount * Quantity) AS Total FROM dbo.Orders"
    assert connection.cursor_called is True


def test_value_location_question_scans_live_data_instead_of_table_names(monkeypatch):
    from app.services import assistant as assistant_module
    from app.analysis import live_data_search

    profile = {
        "method": "test_profile",
        "profiled_table_count": 1,
        "total_table_count": 1,
        "failed_table_count": 0,
        "truncated": False,
        "table_identity_map": {
            "T00001": {"schema": "dbo", "table": "OpaqueData"},
        },
        "tables": [{
            "table_id": "T00001",
            "schema": "dbo",
            "table": "OpaqueData",
            "columns": [{"column": "C17", "data_type": "nvarchar"}],
            "sampled_rows": 8,
        }],
        "data_relationships": {"relationships": []},
    }
    semantic_map = {
        "profile_version": "test",
        "table_count": 1,
        "business_concept_hypothesis_count": 0,
        "structural_hypothesis_count": 0,
        "data_shape_hypothesis_count": 0,
        "data_relationship_count": 0,
        "business_concept_evidence": {"hypotheses": []},
        "structural_role_evidence": {"hypotheses": []},
        "data_shape_evidence": {"hypotheses": []},
    }

    class FakeStore:
        def _cache_key(self, value):
            return "corrections"

        def get_cached_analysis(self, snapshot_id, category, version):
            if category == "table_profile":
                return profile
            if category == "semantic_map":
                return semantic_map
            return None

    ollama = FakeOllama([
        _question_plan(
            action="stored_value_search",
            semantic_operation="existence",
            search_stored_values=True,
        ),
        json.dumps({"terms": ["لوله", "pipe"]}),
    ])
    monkeypatch.setattr(assistant_module, "OllamaClient", FakeOllama)

    def fake_execute_select(connection, sql, max_rows, timeout, parameters):
        assert "[dbo].[OpaqueData]" in sql
        assert "[C17]" in sql
        assert parameters == ["لوله", "pipe"]
        assert "WITH [search_terms]([term])" in sql
        assert "CHARINDEX(search_terms.[term], " in sql
        return {"rows": [{
            "scan_unit_id": "0:0",
            "matched_schema": "dbo",
            "matched_table": "OpaqueData",
            "m000": "لوله",
        }]}

    monkeypatch.setattr(live_data_search, "execute_select", fake_execute_select)

    class Connection:
        timeout = 0

    result = DatabaseAssistant(
        ollama, "local-model", knowledge_store=FakeStore(), snapshot_id=1
    ).answer(
        Connection(),
        "لوله در کدام تیبل ها ثبت شده است؟",
        {"catalog": {"table_details": [{"schema_name": "dbo", "table_name": "OpaqueData"}], "columns": [{
            "schema_name": "dbo",
            "object_name": "OpaqueData",
            "column_name": "C17",
            "data_type": "nvarchar",
        }]}, "coverage": {"complete": True}},
    )

    assert result["data"]["source"] == "live_sql_server_data_value_search"
    assert result["data"]["live_data_search"]["complete"] is True
    assert result["data"]["live_data_search"]["matches"][0]["table"] == "OpaqueData"
    assert "تطبیق واقعی" in result["answer"]
    assert "OpaqueData" in result["answer"]
    assert len(ollama.messages) == 2


def test_question_plan_explicitly_selects_stored_value_search():
    from app.services.question_planner import parse_question_plan

    plan = parse_question_plan(json.loads(_question_plan(
        action="stored_value_search", search_stored_values=True,
    )))
    assert plan["search_stored_values"] is True


def test_live_data_search_result_never_claims_no_match_when_scan_is_partial():
    result = DatabaseAssistant._format_live_data_search_result({
        "complete": False,
        "terms_used": ["term"],
        "scanned_table_count": 4,
        "eligible_table_count": 10,
        "failed_table_count": 1,
        "matches": [],
    })

    assert "اسکن داده‌ها کامل نشده" in result["answer"]
    assert "نتیجه ناقص است" in result["answer"]



def test_document_lifecycle_action_is_model_selected():
    from app.services.question_planner import parse_question_plan

    plan = parse_question_plan(json.loads(_question_plan(
        action="document_lifecycle", include_document_lifecycle=True,
    )))
    assert plan["include_document_lifecycle"] is True


@pytest.mark.parametrize("base_url", [
    "https://ollama.example.com",
    "http://192.168.1.20:11434",
    "",
    "not-a-url",
])
def test_transient_lifecycle_status_labels_are_not_sent_to_non_loopback_ollama(base_url):
    client = FakeOllama([])
    client.base_url = base_url

    assert DatabaseAssistant._ollama_endpoint_is_loopback(client) is False


@pytest.mark.parametrize("base_url", [
    "http://127.0.0.1:11434",
    "http://localhost:11434",
    "http://[::1]:11434",
])
def test_loopback_ollama_allows_transient_lifecycle_status_label_context(base_url):
    client = FakeOllama([])
    client.base_url = base_url

    assert DatabaseAssistant._ollama_endpoint_is_loopback(client) is True


def test_planner_context_loads_only_approved_rules_for_current_schema(tmp_path):
    from app.analysis.formula_registry import formula_fingerprint
    from app.knowledge.store import KnowledgeStore

    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    snapshot = _snapshot()
    snapshot["source"] = source
    fingerprint = formula_fingerprint(snapshot)
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "Orders"},
        "measure": {"op": "number", "value": 1},
    }
    approved_id = store.save_business_rule_candidate(
        source, fingerprint, definition, {"evidence": "owner_review"}, "approved_rule"
    )
    store.set_business_rule_candidate_status(
        source, approved_id, fingerprint, "approved", "data-owner"
    )
    store.save_business_rule_candidate(
        source, fingerprint, definition, {"evidence": "unreviewed"}, "pending_rule"
    )
    store.save_business_rule_candidate(
        source, "b" * 64, definition, {"evidence": "old_schema"}, "stale_schema_rule"
    )

    context = DatabaseAssistant(
        FakeOllama([]), "local-model", knowledge_store=store
    )._approved_business_rule_context(snapshot)

    assert len(context) == 1
    assert context[0]["id"] == approved_id
    assert context[0]["status"] == "approved"
    assert context[0]["approved_by"] == "data-owner"



def test_approved_business_rule_context_includes_compiled_catalog_bound_fragments(tmp_path):
    from app.analysis.formula_registry import formula_fingerprint
    from app.knowledge.store import KnowledgeStore

    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    snapshot = {
        "source": source,
        "catalog": {
            "objects": [{
                "schema_name": "dbo", "name": "OrderLine",
                "type_desc": "USER_TABLE",
            }],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "UnitPrice", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Quantity", "data_type": "int"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Status", "data_type": "nvarchar"},
            ],
        },
    }
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {
            "op": "multiply",
            "left": {"op": "column", "name": "UnitPrice"},
            "right": {"op": "column", "name": "Quantity"},
        },
        "conditions": [{
            "op": "eq", "left": {"op": "column", "name": "Status"},
            "right": "Approved",
        }],
        "unit": {"code": "item"},
        "currency": {"code": "USD"},
    }
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    fingerprint = formula_fingerprint(snapshot)
    candidate_id = store.save_business_rule_candidate(
        source, fingerprint, definition, {"method": "test"}, "approved_line_total"
    )
    assert store.set_business_rule_candidate_status(
        source, candidate_id, fingerprint, "approved", "data-owner"
    )

    context = DatabaseAssistant(
        FakeOllama([]), "local-model", knowledge_store=store
    )._compiled_approved_business_rule_context(snapshot)

    assert len(context) == 1
    assert context[0]["compiler_status"] == "compiled_fragments_only"
    assert context[0]["compiled"]["measure_sql"] == "[UnitPrice] * [Quantity]"
    assert context[0]["compiled"]["where_sql"] == "[Status] = ?"
    assert context[0]["compiled"]["execution_ready"] is False



def test_assistant_enforces_selected_approved_business_rule_before_query_execution(
    tmp_path, monkeypatch,
):
    from app.analysis.formula_registry import formula_fingerprint
    from app.knowledge.store import KnowledgeStore
    from app.services import assistant as assistant_module

    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    snapshot = {
        "source": source,
        "catalog": {
            "objects": [{
                "schema_name": "dbo", "name": "OrderLine",
                "type_desc": "USER_TABLE",
            }],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "UnitPrice", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Quantity", "data_type": "int"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Status", "data_type": "nvarchar"},
            ],
            "foreign_keys": [],
        },
        "coverage": {"complete": True},
    }
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {
            "op": "multiply",
            "left": {"op": "column", "name": "UnitPrice"},
            "right": {"op": "column", "name": "Quantity"},
        },
        "conditions": [{
            "op": "eq", "left": {"op": "column", "name": "Status"},
            "right": "Approved",
        }],
        "unit": {"code": "item"},
        "currency": {"code": "USD"},
    }
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    fingerprint = formula_fingerprint(snapshot)
    rule_id = store.save_business_rule_candidate(
        source, fingerprint, definition, {"method": "test"}, "approved_line_total"
    )
    assert store.set_business_rule_candidate_status(
        source, rule_id, fingerprint, "approved", "data-owner"
    )

    executed = []
    def fake_execute(connection, sql, max_rows, timeout, parameters):
        executed.append((sql, parameters))
        return {
            "sql": sql, "columns": ["Total"], "rows": [{"Total": 10}],
            "row_count": 1, "truncated": False,
        }

    monkeypatch.setattr(assistant_module, "execute_select", fake_execute)
    sql = (
        "SELECT SUM(UnitPrice * Quantity) AS Total "
        "FROM dbo.OrderLine WHERE Status = ?"
    )
    intent = json.dumps({
        "rules": [{
            "id": rule_id,
            "relevance": "relevant",
            "confidence": "high",
            "reason": "The requested approved line total matches this measure and status condition.",
        }]
    })
    ollama = FakeOllama([
        intent,
        json.dumps({
            "sql": sql,
            "parameters": ["Approved"],
            "business_rule_ids": [rule_id],
            "explanation": "Approved line total",
            "chart": None,
        }),
        "مجموع مبلغ محاسبه‌شده برابر ۱۰ است.",
    ])

    ollama.opaque_catalog = OpaqueCatalog(snapshot)
    result = DatabaseAssistant(
        ollama, "local-model", knowledge_store=store
    ).answer(FakeConnection(), "مجموع مبلغ ردیف‌های تأییدشده", snapshot)

    assert len(executed) == 1
    assert executed[0] == (sql, ["Approved"])
    assert result["data"]["business_rule_validation"][0]["id"] == rule_id
    assert result["data"]["business_rule_validation"][0]["conformance"]["valid"] is True
    assert "Current-schema owner-approved rules" in ollama.messages[1][1]["content"]
    assert any("Approved business-rule definitions" in message["content"]
               for message in ollama.messages[2] if message["role"] == "user")
    assert any("pre-SQL semantic intent extraction" in message["content"]
               for message in ollama.messages[2] if message["role"] == "user")



def test_approved_effective_date_rule_compiles_only_with_explicit_date_range(tmp_path):
    from app.analysis.formula_registry import formula_fingerprint
    from app.knowledge.store import KnowledgeStore

    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    snapshot = {
        "source": source,
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "OrderLine"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Amount", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "EffectiveAt", "data_type": "datetime2"},
            ],
        },
    }
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {"op": "column", "name": "Amount"},
        "effective_date": {"column": "EffectiveAt", "timezone": "UTC"},
        "unit": {"code": "item"},
        "currency": {"code": "USD"},
    }
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    fingerprint = formula_fingerprint(snapshot)
    rule_id = store.save_business_rule_candidate(
        source, fingerprint, definition, {"method": "test"}, "effective_amount"
    )
    assert store.set_business_rule_candidate_status(
        source, rule_id, fingerprint, "approved", "data-owner"
    )

    assistant = DatabaseAssistant(
        FakeOllama([]), "local-model", knowledge_store=store
    )
    context = assistant._compiled_approved_business_rule_context(
        snapshot, effective_date_range=("2026-01-01", "2027-01-01")
    )

    assert context[0]["compiler_status"] == "compiled_fragments_only"
    assert context[0]["compiled"]["parameters"] == ["2026-01-01", "2027-01-01"]
    assert "[EffectiveAt] >= ?" in context[0]["compiled"]["where_sql"]
    assert "[EffectiveAt] < ?" in context[0]["compiled"]["where_sql"]



def test_assistant_blocks_missing_required_filter_after_semantic_rule_preflight(
    tmp_path, monkeypatch,
):
    from app.analysis.formula_registry import formula_fingerprint
    from app.knowledge.store import KnowledgeStore
    from app.services import assistant as assistant_module

    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    snapshot = {
        "source": source,
        "catalog": {
            "objects": [{
                "schema_name": "dbo", "name": "OrderLine",
                "type_desc": "USER_TABLE",
            }],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "UnitPrice", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Quantity", "data_type": "int"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Status", "data_type": "nvarchar"},
            ],
            "foreign_keys": [],
        },
        "coverage": {"complete": True},
    }
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {
            "op": "multiply",
            "left": {"op": "column", "name": "UnitPrice"},
            "right": {"op": "column", "name": "Quantity"},
        },
        "conditions": [{
            "op": "eq", "left": {"op": "column", "name": "Status"},
            "right": "Approved",
        }],
        "unit": {"code": "item"},
        "currency": {"code": "USD"},
    }
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    fingerprint = formula_fingerprint(snapshot)
    rule_id = store.save_business_rule_candidate(
        source, fingerprint, definition, {"method": "test"}, "approved_line_total"
    )
    assert store.set_business_rule_candidate_status(
        source, rule_id, fingerprint, "approved", "data-owner"
    )

    executed = []
    monkeypatch.setattr(
        assistant_module, "execute_select",
        lambda *args, **kwargs: executed.append((args, kwargs)),
    )
    intent = json.dumps({
        "rules": [{
            "id": rule_id,
            "relevance": "relevant",
            "confidence": "high",
            "reason": "The requested approved line total matches this measure and status condition.",
        }]
    })
    ollama = FakeOllama([
        intent,
        json.dumps({
            "sql": (
                "SELECT SUM(UnitPrice * Quantity) AS Total "
                "FROM dbo.OrderLine"
            ),
            "parameters": [],
            "business_rule_ids": [],
            "explanation": "Unfiltered line total",
        }),
    ])
    ollama.opaque_catalog = OpaqueCatalog(snapshot)

    result = DatabaseAssistant(
        ollama, "local-model", knowledge_store=store
    ).answer(FakeConnection(), "مجموع مبلغ ردیف‌های تأییدشده", snapshot)

    assert result["sql"] is None
    assert result["data"]["validation"] == "approved_business_rule_conformance_failed"
    assert result["data"]["business_rule_id"] == rule_id
    assert result["data"]["execution_blocked"] is True
    assert executed == []


def test_embedding_retrieval_augments_autonomous_discovery_candidates(monkeypatch):
    from app.analysis import semantic_embedding_retrieval

    calls = []

    def fake_rank(profile, question, ollama, model, store, snapshot_id, limit):
        calls.append((profile, question, model, store, snapshot_id, limit))
        return [
            {"table_id": "T2", "retrieval_method": "snapshot_scoped_semantic_embedding"},
            {"table_id": "T1", "retrieval_method": "snapshot_scoped_semantic_embedding"},
        ]

    monkeypatch.setattr(
        semantic_embedding_retrieval, "rank_profile_tables_by_embedding", fake_rank
    )

    class EmbeddingOllama:
        def embed(self, model, inputs):
            return [[1.0]]

    store = object()
    assistant = DatabaseAssistant(
        EmbeddingOllama(), "chat-model", knowledge_store=store,
        snapshot_id=17, embedding_model="embedding-model",
    )
    candidates = [{"table_id": "T1", "retrieval_method": "structural"}]

    result = assistant._augment_profile_candidates_with_embeddings(
        {"tables": []}, "find unknown business records", candidates, limit=40
    )

    assert result is candidates
    assert [item["table_id"] for item in result] == ["T1", "T2"]
    assert calls == [
        ({"tables": []}, "find unknown business records",
         "embedding-model", store, 17, 40)
    ]


def test_embedding_retrieval_failure_preserves_existing_discovery_candidates(monkeypatch):
    from app.analysis import semantic_embedding_retrieval
    from app.ollama import OllamaError

    def fail_rank(*args, **kwargs):
        raise OllamaError("embedding service unavailable")

    monkeypatch.setattr(
        semantic_embedding_retrieval, "rank_profile_tables_by_embedding", fail_rank
    )

    class EmbeddingOllama:
        def embed(self, model, inputs):
            return [[1.0]]

    candidates = [{"table_id": "T1", "retrieval_method": "structural"}]
    assistant = DatabaseAssistant(
        EmbeddingOllama(), "chat-model", knowledge_store=object(),
        snapshot_id=17, embedding_model="embedding-model",
    )

    result = assistant._augment_profile_candidates_with_embeddings(
        {"tables": []}, "question", candidates
    )

    assert result == candidates


def test_static_module_join_lineage_is_available_to_query_planner():
    profile_candidates = [{"schema": "dbo", "table": "OpaqueHeader"}]
    join = {
        "select_id": "select:1",
        "join_type": "INNER",
        "target_table": "dbo.OpaqueLine",
        "equality_pairs": [{
            "left": {
                "source_schema": "dbo", "source_name": "OpaqueHeader",
                "column": "A1", "status": "resolved",
            },
            "right": {
                "source_schema": "dbo", "source_name": "OpaqueLine",
                "column": "B7", "status": "resolved",
            },
        }],
        "relationship_validated": False,
        "cardinality_validated": False,
    }
    snapshot = {"module_analysis": {"modules": [{
        "schema": "dbo",
        "name": "vw_Opaque",
        "parse_status": "parsed",
        "tables": [{"schema": "dbo", "name": "OpaqueHeader"}],
        "join_evidence": [join],
    }]}}

    result = DatabaseAssistant._relevant_static_module_evidence(
        profile_candidates, snapshot
    )

    assert result["module_count"] == 1
    assert result["modules"][0]["join_evidence"] == [join]
    assert result["modules"][0]["evidence_status"] == (
        "live_binding_check_is_not_business_semantic_validation"
    )


def test_data_derived_value_terms_are_withheld_from_nonlocal_model_context():
    from app.services.assistant import DatabaseAssistant

    candidates = [{
        "table_id": "T00001",
        "columns": [{
            "column": "C01",
            "sample_value_semantics": {
                "observed_tokens": ["approved"],
                "observed_token_frequencies": {"approved": 5},
                "value_shape": {"sample_count": 8},
            },
        }],
    }]

    remote_safe = DatabaseAssistant._model_safe_profile_candidates(
        candidates, allow_value_terms=False
    )
    local_allowed = DatabaseAssistant._model_safe_profile_candidates(
        candidates, allow_value_terms=True
    )

    remote_semantics = remote_safe[0]["columns"][0]["sample_value_semantics"]
    local_semantics = local_allowed[0]["columns"][0]["sample_value_semantics"]
    assert "observed_tokens" not in remote_semantics
    assert "observed_token_frequencies" not in remote_semantics
    assert remote_semantics["value_shape"] == {"sample_count": 8}
    assert local_semantics["observed_tokens"] == ["approved"]
    assert candidates[0]["columns"][0]["sample_value_semantics"]["observed_tokens"] == ["approved"]


def test_parse_ignores_auxiliary_model_fields():
    payload = DatabaseAssistant._parse(json.dumps({
        "sql": "SELECT 1",
        "explanation": "ok",
        "reasoning": "auxiliary model output",
        "metadata": {"provider": "ollama"},
    }))
    assert payload == {"sql": "SELECT 1", "explanation": "ok"}


def test_parse_rejects_json_without_supported_planner_fields():
    with pytest.raises(AssistantError, match="invalid structure"):
        DatabaseAssistant._parse(json.dumps({"reasoning": "not a planner response"}))



def test_data_quality_context_is_bounded_and_contains_no_raw_values():
    evidence = {
        "data_quality_evidence": {
            "method": "quality-v3",
            "status": "assessed",
            "summary": {"signals": 1, "assessed_columns": 2},
            "tables": [{
                "table_id": "T1",
                "schema": "lab",
                "table": "opaque",
                "sample_size": 4,
                "columns": [{
                    "column": "A1",
                    "data_type": "nvarchar",
                    "sample_size": 4,
                    "assessment_status": "assessed_with_signals",
                    "sample_covers_estimated_table": True,
                    "assessment_scope": "sample_matches_catalog_row_estimate",
                    "null_ratio": 0.5,
                    "distinct_ratio": 0.5,
                    "signals": [{
                        "code": "high_null_ratio",
                        "severity": "high",
                        "observed_ratio": 0.5,
                        "message": "sample warning",
                        "raw_value": "must-not-appear",
                    }],
                }],
            }],
            "raw_values_disclosed": False,
        },
    }

    result = DatabaseAssistant._data_quality_context(evidence, {"T1"})

    assert result["summary"]["signals"] == 1
    assert result["tables"][0]["columns"][0]["sample_covers_estimated_table"] is True
    assert result["tables"][0]["columns"][0]["signals"][0]["code"] == "high_null_ratio"
    assert "Do not impute or discard NULL rows automatically" in (
        result["tables"][0]["columns"][0]["normalization_guidance"][0]
    )
    assert "must-not-appear" not in repr(result)
    assert DatabaseAssistant._data_quality_context(evidence, {"T2"})["tables"] == []
