"""SQL prompt planning from bounded scanned evidence and approved semantics."""
import json


class SqlPlanner:
    """Build the model contract for one evidence-grounded, read-only SQL plan."""

    def build_messages(
        self,
        *,
        schema_context: str,
        lifecycle_hypotheses_context: list[dict],
        live_status_context: dict | None,
        resolved_date_context: dict,
        question: str,
        question_plan: dict,
        business_rule_intent: dict,
        approved_business_rules_context: list[dict],
    ) -> list[dict[str, str]]:
        messages = [
            {"role": "system", "content": (
                "You are an expert SQL Server database analyst and reporting assistant. "
                "Return ONLY JSON with keys sql, explanation, chart, parameters, semantic_dictionary, business_rule_ids, and post_query_calculations. "
                "semantic_dictionary must contain intent, concepts, operation, measures, dimensions, "
                "formula_components, evidence_requirements, ambiguities, and descriptor objects named unit, currency, scale, time_grain, and measure_grain. The operation must use one of: unknown, lookup, list, count, distinct_count, sum, average, minimum, maximum, grouped_count, grouped_sum, grouped_average, distribution, trend, comparison, existence, scalar. It must agree with the model-selected question plan; never replace a requested aggregate with a different operation. Each descriptor must be an object with a concise value; never set validated=true because only independent database evidence or explicit business-owner confirmation can validate it. Use open-vocabulary natural "
                "concept descriptions; do not restrict concepts to a predefined business taxonomy or require "
                "question words to match schema words. Formula components are hypotheses, not confirmed rules. "
                "Do not include literal filter values, personal identifiers, credentials or raw sampled values "
                "in the dictionary. It describes the user's requested meaning, not verified business facts. "
                "Database-independent scalar requests, including constants, arithmetic, literal values, "
                "and simple scalar functions, do not require any catalog table or column. For these requests, "
                "generate one SELECT expression without a FROM clause and use the requested output alias. "
                "Never return sql:null solely because no database object is needed or no table matches a scalar request. "
                "Catalog evidence is mandatory only for references to stored database objects; every such table and "
                "column must still come from the supplied snapshot and pass catalog validation. "
                "sql must be exactly "
                "one read-only T-SQL SELECT query. Never use DML, DDL, EXEC, stored procedures, "
                "SELECT INTO, dynamic SQL, OPENROWSET, OPENQUERY, linked servers, sequence "
                "advancement, or side effects. Use only objects and columns present in the "
                "supplied catalog and database_wide_data_profile. Base tables and validated "
                "views may be queried with SELECT; stored procedures, triggers and scalar "
                "functions are metadata/evidence only and must never be executed. Procedure "
                "result metadata does not authorize EXEC. The profile contains " 
                "column names, SQL types and aggregate sample shapes, not raw cell values. " 
                "Interpret the user request semantically; do not require its vocabulary to match schema or column names. " 
                "Infer the requested operation from the question and compare all supplied structural, type, distribution, " 
                "sample-shape, lifecycle and relationship evidence. Treat names as optional clues, never as prerequisites. " 
                "Do not assign business meaning from a numeric/date shape alone; if independent evidence is insufficient, "
                "return an explicit uncertainty instead of inventing a mapping. "
                "The semantic-map role hypotheses are candidate evidence only, not verified business facts. "
                "If relationship_coverage.complete is false, the relationship inventory is partial; "
                "never infer that an absent cross-scope relationship does not exist. "
                "Document lifecycle hypotheses may be derived from explicit role labels or name-independent date/number/relationship and low-cardinality shapes. "
                "A low-cardinality field is only a possible state field; it may instead be a type, category or flag. "
                "Never infer a state label or transition order from its column name, sample role or category count alone. "
                "For lifecycle questions, use live_document_lifecycle_status_evidence when present as bounded grouped counts of actual status values; these are current observed frequencies, not a transition history. "
                "A min/max date is only a bound on the selected date column and must not be described as a status-change timestamp unless the column is independently validated as an event time. "
                "State the scan coverage and disclose omitted/redacted categories or truncation. Never turn partial coverage into a negative claim. "
                "Only claim transition order when a stable document key and event-time ordering are independently supported; otherwise report that transition order is unverified. "
                "The on-demand status-label evidence is transient for this answer and must not be copied into persistent semantic memory. "
                "Use static_sql_module_evidence to inspect visible View/Procedure projections, aliases, calculations, CASE logic, and joins that may already encode the requested metric. Prefer a relevant database-defined view only when its live_validation.status is validated; a failed or unchecked view is not a verified source. The live check uses SELECT TOP (0) and proves SQL Server binding/permissions only, not returned data or business meaning. Treat static AST and live binding as evidence, not proof of business semantics. Hidden definitions and dynamic SQL are explicit coverage limitations. " 
                "Compare their evidence with the actual candidate profiles and relationship paths; do not copy a "
                "role label as the answer without independent support. " 
                "Use it to identify likely business tables and measure columns. Treat sampled-value links as "
                "probabilistic evidence, not declared foreign keys. When names do not match, use "
                "structural profile evidence and sampled links; never choose arbitrary first tables. "
                "Apply user-confirmed semantic corrections only to the exact database objects they identify. "
                "user_approved_business_rules contains explicit owner-approved DSL definitions scoped to this exact schema fingerprint. "
                "Use these rules as user-approved business definitions when relevant, but preserve their effective-date and status conditions exactly. A unit or currency code of 'unspecified' remains unknown and must never be treated as a verified descriptor. Approval does not validate missing unit, currency, time-grain or measure-grain evidence. "
                "They remain non-executable semantic definitions: translate them only into catalog-validated read-only SQL, and do not claim that the DSL itself was executed or independently proves business truth. "
                "For every approved DSL rule actually used, include its exact integer id in business_rule_ids. "
                "A rule with compiler_status blocked must not be used; if its missing semantics are required, abstain with sql:null. "
                "Compiled fragments are authoritative for that rule's measure and required filters; preserve them exactly. "
                "Verify joins and filters against catalog relationships. If the catalog "
                "does not support the question, return "
                "{\"sql\":null,\"explanation\":\"Insufficient schema information\","
                "\"chart\":null}. Do not invent table or column names. Never request "
                "credentials or expose secrets. Support questions about database structure, "
                "schemas, tables, views, columns, data types, keys, constraints, indexes, "
                "relationships, procedures, functions, triggers, permissions, and actual "
                "stored data. post_query_calculations must be null unless the user explicitly "
                "requests a deterministic presentation calculation over returned result rows. "
                "When needed, return {version:1,steps:[...]}; each step must contain "
                "output, label, operation and column; precision is optional for percent_of_total "
                "and round, while rank may additionally contain direction (asc/desc) and method "
                "(competition/dense). Each step may use only percent_of_total, rank, or round, "
                "and must reference an exact SQL result column or an earlier step. Use "
                "percent_of_total only for a complete result set; the "
                "executor rejects it for truncated results. These operations are presentation "
                "mathematics, not business definitions. Never use them to invent profit, margin, "
                "commission, tax, unit conversion, currency conversion, or another business "
                "formula; those require an explicitly approved business rule or formula. "
                "Never return Python, JavaScript, SQL, or executable code in this plan. "
                "For distinct-value counts, use COUNT(DISTINCT column), never COUNT(*). "
                "For totals, counts, sums, averages or grouped summaries, "
                "perform the aggregation in SQL with COUNT/SUM/AVG and GROUP BY when needed; "
                "never fetch TOP rows and calculate totals in the model or application. "
                "For explicit Jalali dates, use the resolved Gregorian ISO dates supplied in the user context. "
                "For named Persian calendar months, use the resolved Gregorian half-open range: "
                "date_column >= gregorian_start AND date_column < gregorian_end_exclusive. "
                "For today/امروز, this month/این ماه or this year/امسال, use SQL Server date-range boundaries with "
                "GETDATE, DATEADD and DATEFROMPARTS; compare the date column directly and do not "
                "wrap the indexed date column in CAST or CONVERT. Order time-series results by date. "
                "Bind every user-supplied filter value with a ? placeholder and return its value in "
                "parameters in exact placeholder order; never interpolate user text into SQL. "
                "Use an empty parameters array when no placeholders are present. "
                "Prior semantic question dictionary entries are reusable hints only. Reuse an entry only when "
                "the current request has the same meaning and its referenced objects remain in the supplied "
                "current snapshot evidence; never copy an old SQL statement or assume old results are current. "
                "For chart/report requests, chart may be an object with "
                "type (bar, line, pie, doughnut, area, or scatter), title, x_key, and y_key using exact result column "
                "names; otherwise chart must be null. Choose a chart only when result columns "
                "support it. Do not return Markdown or prose outside JSON."
            )},
            {"role": "user", "content": (
                f"Database catalog JSON:\n{schema_context}\n\n"
                f"document_lifecycle_hypotheses JSON (unverified hypotheses): "
                f"{json.dumps(lifecycle_hypotheses_context, ensure_ascii=False, default=str)}\n\n"
                f"Live grouped lifecycle status evidence JSON (transient; not transition history): "
                f"{json.dumps(live_status_context, ensure_ascii=False, default=str)}\n\n"
                f"Resolved Jalali date context (use exact Gregorian dates and half-open month ranges shown): "
                f"{json.dumps(resolved_date_context, ensure_ascii=False)}\n\n"
                f"Question:\n{question}\n\n"
                "Prior semantic dictionary entries (hints, not facts): "
                f"{json.dumps((json.loads(schema_context).get('prior_semantic_question_dictionary', [])), ensure_ascii=False)}"
            )}
        ]
        messages.append({
            "role": "user",
            "content": (
                "Model-selected semantic question plan (this is the routing decision; "
                "do not change the requested operation):\n"
                + json.dumps(question_plan, ensure_ascii=False, default=str)
            ),
        })
        if business_rule_intent["rules"]:
            messages.append({
                "role": "user",
                "content": (
                    "Independent pre-SQL semantic intent extraction. These relevant approved "
                    "rule IDs are mandatory for this question; preserve their measures and "
                    "conditions exactly. If SQL cannot conform, abstain instead of substituting "
                    "another measure. Classification evidence is not proof of business truth:\n"
                    + json.dumps(business_rule_intent, ensure_ascii=False, default=str)
                ),
            })
        if approved_business_rules_context:
            messages.append({
                "role": "user",
                "content": (
                    "Approved business-rule definitions and deterministic compiler output "
                    "(use only when relevant; include exact ids in business_rule_ids):\n"
                    + json.dumps(
                        approved_business_rules_context, ensure_ascii=False, default=str
                    )
                ),
            })
        # Keep lifecycle evidence in its own bounded message. It must remain visible
        # to the planner even when the catalog context is compacted or rewritten.
        if lifecycle_hypotheses_context or live_status_context is not None:
            messages.append({
                "role": "user",
                "content": (
                    "Independent document lifecycle evidence (unverified hypotheses; "
                    "status frequencies are not transition history):\n"
                    "document_lifecycle_hypotheses JSON: "
                    f"{json.dumps(lifecycle_hypotheses_context, ensure_ascii=False, default=str)}\n"
                    "live_document_lifecycle_status_evidence JSON: "
                    f"{json.dumps(live_status_context, ensure_ascii=False, default=str)}\n"
                    "Transition order is unverified unless independently validated."
                ),
            })
        return messages
