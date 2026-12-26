"""Model-driven question planning for SQL Server database analysis."""

import json


class QuestionPlanError(ValueError):
    """Raised when the model returns an unsafe or incomplete question plan."""


CATALOG_COLLECTIONS = {
    "tables", "views", "objects", "columns", "primary_keys", "unique_constraints",
    "check_constraints", "default_constraints", "foreign_keys", "indexes",
    "modules", "module_analysis", "module_projections", "module_joins", "module_references",
    "procedure_result_columns", "function_signatures", "triggers", "database_triggers", "schemas", "synonyms",
    "dependencies", "sequences", "types", "table_types",
    "xml_schema_collections", "principals", "role_memberships", "permissions",
    "extended_properties", "external_tables", "partition_schemes",
    "fulltext_indexes", "database", "server_info", "metadata_permissions", "relationships",
}
CATALOG_OPERATIONS = {"count", "list", "describe", "relationships"}
QUESTION_ACTIONS = {
    "catalog_query", "semantic_discovery", "stored_value_search",
    "document_lifecycle", "data_report", "clarify",
}
SEMANTIC_OPERATIONS = {
    "unknown", "lookup", "list", "count", "distinct_count", "sum", "average", "minimum",
    "maximum", "grouped_count", "grouped_sum", "grouped_average",
    "distribution", "trend", "comparison", "existence", "scalar",
}
FILTER_KEYS = {"schema", "name", "table", "column", "type", "contains"}


def build_question_plan_messages(question, context):
    """Build the language-model request without lexical intent rules."""
    return [
        {
            "role": "system",
            "content": (
                "You are the question planner for a SQL Server data-mining assistant. "
                "Understand the user's request from its meaning, the supplied scanned "
                "catalog, profile evidence, relationships and semantic hypotheses. "
                "Do not classify by fixed keywords, phrases, or language-specific rules. "
                "The user may ask in Persian or another language. Choose exactly one action: "
                "catalog_query, semantic_discovery, stored_value_search, document_lifecycle, "
                "data_report, or clarify. "
                "catalog_query is for persisted database metadata such as schemas, objects, "
                "tables, columns, keys, constraints, indexes, modules, module analysis, module AST projections, "
                "module joins, module references, triggers, dependencies "
                "and permissions; return a catalog_request with a collection, operation, "
                "filters and limit. Use only a collection from available_catalog_collections. "
                "semantic_discovery is for identifying which objects, tables, columns or "
                "relationships likely represent a requested concept. stored_value_search is "
                "for locating a user-mentioned concept or value inside actual stored rows; "
                "it triggers a bounded, parameterized read-only search. document_lifecycle is "
                "for questions requiring observed document/process states or history. "
                "data_report is for retrieving or calculating actual data through a bounded "
                "read-only SQL query. clarify is required when the target or requested "
                "calculation cannot be determined responsibly. "
                "Do not invent table names, columns, business definitions, units, joins, "
                "statuses, or formulas. Distinguish declared relationships from inferred "
                "sample relationships and respect relationship_coverage. "
                "Use database_inventory as the authoritative coverage summary for all SQL Server "
                "object families, including tables, views, procedures, functions and triggers. "
                "Use catalog_coverage and profile_coverage to disclose incomplete scans; an "
                "unavailable or unprofiled object is unknown, not absent. Use the supplied "
                "catalog evidence to decide whether a question is answerable from the local "
                "index or needs live data. "
                "Return only one JSON object with keys action, confidence, semantic_operation, "
                "required_aggregates, catalog_request, search_stored_values, include_document_lifecycle, "
                "clarifying_question, and rationale. confidence must be from 0 to 1. "
                "semantic_operation must be one of: unknown, lookup, list, count, distinct_count, sum, "
                "average, minimum, maximum, grouped_count, grouped_sum, grouped_average, "
                "distribution, trend, comparison, existence, scalar. "
                "required_aggregates must list every requested aggregate function using only "
                "COUNT, SUM, AVG, MIN or MAX; use an empty array when none is requested. "
                "For distinct-value counts, select semantic_operation distinct_count and require COUNT; "
                "the SQL must use COUNT(DISTINCT column), never COUNT(*). "
                "catalog_request must contain collection, operation, filters and limit. "
                "For operation relationships, collection must be relationships or foreign_keys. "
                "filters may contain only schema, name, table, column, type and contains. "
                "Do not include SQL. Do not copy raw sample values or personal data into "
                "the plan. Keep rationale short."
            ),
        },
        {
            "role": "user",
            "content": (
                "Question:\n" + str(question)
                + "\n\nScanned database evidence and available actions:\n"
                + json.dumps(
                    context, ensure_ascii=False, default=str
                )
            ),
        },
    ]


def parse_question_plan(value):
    """Validate the model's routing decision before any action is executed."""
    if not isinstance(value, dict):
        raise QuestionPlanError("question_plan_not_object")
    action = str(value.get("action") or "").strip().casefold()
    if action not in QUESTION_ACTIONS:
        raise QuestionPlanError("question_plan_action_invalid")
    if isinstance(value.get("confidence"), bool):
        raise QuestionPlanError("question_plan_confidence_invalid")
    try:
        confidence = float(value.get("confidence"))
    except (TypeError, ValueError):
        raise QuestionPlanError("question_plan_confidence_invalid") from None
    if not 0 <= confidence <= 1:
        raise QuestionPlanError("question_plan_confidence_out_of_range")

    raw_semantic_operation = value.get("semantic_operation")
    semantic_operation = str(raw_semantic_operation or "unknown").strip().casefold()
    if semantic_operation not in SEMANTIC_OPERATIONS:
        raise QuestionPlanError("question_plan_semantic_operation_invalid")
    required_aggregates = value.get("required_aggregates") or []
    if (
        not isinstance(required_aggregates, list)
        or len(required_aggregates) > 5
        or any(
            str(item).upper() not in {"COUNT", "SUM", "AVG", "MIN", "MAX"}
            for item in required_aggregates
        )
    ):
        raise QuestionPlanError("question_plan_aggregates_invalid")
    required_aggregates = sorted({str(item).upper() for item in required_aggregates})

    search_stored_values = value.get("search_stored_values", False)
    include_document_lifecycle = value.get("include_document_lifecycle", False)
    if not isinstance(search_stored_values, bool) or not isinstance(include_document_lifecycle, bool):
        raise QuestionPlanError("question_plan_flags_invalid")

    request = value.get("catalog_request")
    normalized_request = None
    if action == "catalog_query":
        if not isinstance(request, dict):
            raise QuestionPlanError("catalog_request_missing")
        collection = str(request.get("collection") or "").strip().casefold()
        operation = str(request.get("operation") or "").strip().casefold()
        if collection not in CATALOG_COLLECTIONS:
            raise QuestionPlanError("catalog_collection_not_allowed")
        if operation not in CATALOG_OPERATIONS:
            raise QuestionPlanError("catalog_operation_not_allowed")
        if operation == "relationships" and collection not in {"relationships", "foreign_keys"}:
            raise QuestionPlanError("catalog_relationship_collection_invalid")
        filters = request.get("filters") or {}
        if not isinstance(filters, dict) or set(filters) - FILTER_KEYS:
            raise QuestionPlanError("catalog_filters_invalid")
        clean_filters = {}
        for key, raw in filters.items():
            if raw is None:
                continue
            if not isinstance(raw, str) or len(raw) > 256:
                raise QuestionPlanError("catalog_filter_value_invalid")
            clean_filters[key] = raw.strip()[:256]
        try:
            limit = int(request.get("limit", 20))
        except (TypeError, ValueError):
            limit = 20
        normalized_request = {
            "collection": collection,
            "operation": operation,
            "filters": clean_filters,
            "limit": min(max(limit, 1), 100),
        }

    if action == "stored_value_search":
        search_stored_values = True
    if action == "document_lifecycle":
        include_document_lifecycle = True

    clarifying_question = str(value.get("clarifying_question") or "").strip()[:600]
    rationale = str(value.get("rationale") or "").strip()[:500]
    if action == "clarify" and not clarifying_question:
        raise QuestionPlanError("clarifying_question_missing")

    return {
        "action": action,
        "confidence": confidence,
        "semantic_operation": semantic_operation,
        "required_aggregates": required_aggregates,
        "catalog_request": normalized_request,
        "search_stored_values": search_stored_values,
        "include_document_lifecycle": include_document_lifecycle,
        "clarifying_question": clarifying_question,
        "rationale": rationale,
    }
