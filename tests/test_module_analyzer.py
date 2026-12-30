from app.analysis.module_analyzer import analyze_module_definitions


def test_analyzer_extracts_tables_columns_joins_functions_and_catalog_dependencies():
    modules = [{
        "schema_name": "reporting",
        "name": "vw_sales",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW reporting.vw_sales AS
            SELECT c.CustomerName, SUM(i.TotalAmount) AS TotalSales
            FROM dbo.Invoice AS i
            INNER JOIN dbo.Customer AS c ON c.CustomerID = i.CustomerID
            GROUP BY c.CustomerName
        """,
    }]
    dependencies = [{
        "referencing_schema": "reporting",
        "referencing_object": "vw_sales",
        "referenced_schema_name": "dbo",
        "referenced_entity_name": "Invoice",
        "referenced_database_name": None,
        "referenced_server_name": None,
        "is_ambiguous": False,
        "is_caller_dependent": False,
        "is_schema_bound_reference": False,
    }]

    result = analyze_module_definitions(modules, dependencies)
    module = result["modules"][0]

    assert module["parse_status"] == "parsed"
    total_sales = next(
        item for item in module["projections"] if item["alias"] == "TotalSales"
    )
    assert total_sales["expression_facts"]["referenced_columns"] == ["TotalAmount"]
    assert total_sales["expression_facts"]["aggregate_functions"] == ["SUM"]
    assert total_sales["expression_facts"]["formula_candidate"] is True
    assert total_sales["expression_facts"]["business_meaning_validated"] is False
    assert {item["name"] for item in module["tables"]} == {"Invoice", "Customer"}
    assert {item["name"] for item in module["columns"]} >= {
        "CustomerName", "TotalAmount", "CustomerID"
    }
    assert module["join_count"] == 1
    assert "SUM" in module["functions"]
    assert module["catalog_dependencies"][0]["object"] == "Invoice"
    assert result["summary"]["parsed_module_count"] == 1


def test_analyzer_reports_hidden_definitions_without_inventing_references():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "encrypted_proc",
        "type_desc": "SQL_STORED_PROCEDURE",
        "definition": None,
    }])

    module = result["modules"][0]
    assert module["definition_status"] == "hidden_or_empty"
    assert module["parse_status"] == "not_attempted"
    assert module["tables"] == []
    assert result["summary"]["hidden_or_empty_definition_count"] == 1


def test_analyzer_keeps_catalog_dependencies_separate_from_ast_references():
    result = analyze_module_definitions(
        [{
            "schema_name": "dbo",
            "name": "p_report",
            "type_desc": "SQL_STORED_PROCEDURE",
            "definition": "CREATE PROCEDURE dbo.p_report AS SELECT 1 AS value",
        }],
        [{
            "referencing_schema": "dbo",
            "referencing_object": "p_report",
            "referenced_schema_name": "dbo",
            "referenced_entity_name": "RuntimeOnlyObject",
            "referenced_database_name": None,
            "referenced_server_name": None,
            "is_ambiguous": False,
            "is_caller_dependent": True,
            "is_schema_bound_reference": False,
        }],
    )

    module = result["modules"][0]
    assert module["parse_status"] == "parsed"
    assert module["tables"] == []
    assert module["catalog_dependencies"][0]["object"] == "RuntimeOnlyObject"
    assert module["catalog_dependencies"][0]["is_caller_dependent"] is True

def test_analyzer_redacts_string_literals_from_projection_evidence():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_private_filter",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_private_filter AS
            SELECT
                CASE WHEN status_code = 'CONFIDENTIAL-STATUS'
                     THEN amount * 100 ELSE 0 END AS calculated_amount
            FROM dbo.transactions
        """,
    }])

    module = result["modules"][0]
    expression = module["projections"][0]["expression"]

    assert "CONFIDENTIAL-STATUS" not in expression
    assert "[REDACTED_STRING_LITERAL]" in expression
    assert "* 100" in expression
    assert module["parse_status"] == "parsed"

def test_analyzer_parse_failure_does_not_expose_source_fragments():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "broken_view",
        "type_desc": "VIEW",
        "definition": "CREATE VIEW dbo.broken_view AS SELECT 'PRIVATE-TOKEN' FROM",
    }])

    module = result["modules"][0]
    assert module["parse_status"] == "failed"
    assert module["parse_error"] == "ParseError"
    assert "PRIVATE-TOKEN" not in str(module)




def test_analyzer_extracts_arithmetic_and_case_structure_without_claiming_semantics():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_calculation",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_calculation AS
            SELECT
                CASE WHEN quantity > 0
                     THEN quantity * unit_price - discount
                     ELSE 0 END AS net_value
            FROM dbo.detail
        """,
    }])

    facts = result["modules"][0]["projections"][0]["expression_facts"]
    assert facts["referenced_columns"] == ["discount", "quantity", "unit_price"]
    assert facts["arithmetic_operators"] == ["subtract", "multiply"]
    assert facts["contains_case_expression"] is True
    assert facts["formula_candidate"] is True
    assert facts["business_meaning_validated"] is False


def test_analyzer_resolves_join_equality_pairs_and_projection_lineage_by_alias():
    result = analyze_module_definitions([{
        "schema_name": "reporting",
        "name": "vw_invoice_totals",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW reporting.vw_invoice_totals AS
            SELECT SUM(i.TotalAmount) AS InvoiceTotal,
                   c.CustomerName AS Customer
            FROM dbo.Invoice AS i
            INNER JOIN dbo.Customer AS c
                ON c.CustomerID = i.CustomerID
            GROUP BY c.CustomerName
        """,
    }])
    module = result["modules"][0]
    total = next(p for p in module["projections"] if p["alias"] == "InvoiceTotal")
    customer = next(p for p in module["projections"] if p["alias"] == "Customer")

    assert total["lineage_status"] == "resolved"
    assert total["source_tables"] == ["dbo.Invoice"]
    assert {column["column"] for column in total["source_columns"]} == {"TotalAmount"}
    assert customer["lineage_status"] == "resolved"
    assert customer["source_tables"] == ["dbo.Customer"]

    join = module["join_evidence"][0]
    assert "INNER" in join["join_type"]
    assert len(join["equality_pairs"]) == 1
    pair = join["equality_pairs"][0]
    assert pair["left"]["column"] == "CustomerID"
    assert pair["right"]["column"] == "CustomerID"
    assert {pair["left"]["source_table"], pair["right"]["source_table"]} == {
        "dbo.Customer", "dbo.Invoice"
    }
    assert join["relationship_validated"] is False
    assert join["cardinality_validated"] is False


def test_analyzer_tracks_both_source_tables_for_multi_table_projection():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_combined",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_combined AS
            SELECT i.TotalAmount + c.CreditLimit AS CombinedValue
            FROM dbo.Invoice i
            LEFT JOIN dbo.Customer c ON c.CustomerID = i.CustomerID
        """,
    }])
    projection = result["modules"][0]["projections"][0]

    assert projection["lineage_status"] == "resolved"
    assert set(projection["source_tables"]) == {"dbo.Invoice", "dbo.Customer"}
    assert {item["column"] for item in projection["source_columns"]} == {
        "TotalAmount", "CreditLimit"
    }
    assert len(projection["join_path"]) == 2
    assert "LEFT" in result["modules"][0]["join_evidence"][0]["join_type"]


def test_analyzer_does_not_guess_unqualified_column_owner_in_join_scope():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_ambiguous",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_ambiguous AS
            SELECT Amount AS Total
            FROM dbo.Invoice i
            JOIN dbo.Adjustment a ON a.InvoiceID = i.InvoiceID
        """,
    }])
    projection = result["modules"][0]["projections"][0]

    assert projection["lineage_status"] == "unresolved"
    assert projection["source_tables"] == []
    assert projection["source_columns"][0]["status"] == "unresolved"


def test_analyzer_marks_ambiguous_alias_as_ambiguous_lineage():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_alias_collision",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_alias_collision AS
            SELECT x.Amount AS Total
            FROM dbo.Invoice x
            JOIN dbo.Adjustment x ON x.InvoiceID = x.InvoiceID
        """,
    }])
    projection = result["modules"][0]["projections"][0]

    assert projection["lineage_status"] == "ambiguous"
    assert projection["source_tables"] == []
    assert projection["source_columns"][0]["status"] == "ambiguous"


def test_analyzer_keeps_non_equality_join_predicate_without_claiming_relationship():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_effective",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_effective AS
            SELECT a.Amount
            FROM dbo.Activity a
            JOIN dbo.Rate r ON a.EventDate >= r.StartDate
        """,
    }])
    join = result["modules"][0]["join_evidence"][0]

    assert ">=" in join["condition"]
    assert join["equality_pairs"] == []
    assert join["relationship_validated"] is False


def test_analyzer_redacts_string_literals_from_join_predicates():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_private_join",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_private_join AS
            SELECT a.Amount
            FROM dbo.Activity a
            JOIN dbo.Status s
              ON s.Code = a.StatusCode AND s.Secret = 'PRIVATE-JOIN-VALUE'
        """,
    }])
    condition = result["modules"][0]["join_evidence"][0]["condition"]

    assert "PRIVATE-JOIN-VALUE" not in condition
    assert "[REDACTED_STRING_LITERAL]" in condition


def test_analyzer_keeps_nested_select_sources_in_their_own_scope():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_nested",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_nested AS
            SELECT q.Amount AS OuterAmount
            FROM (SELECT i.Amount FROM dbo.Invoice i) q
        """,
    }])
    module = result["modules"][0]
    outer = next(p for p in module["projections"] if p["alias"] == "OuterAmount")

    assert outer["lineage_status"] == "unresolved"
    assert outer["source_tables"] == []
    assert any(p["select_id"] == "select:2" for p in module["projections"])


def test_analyzer_keeps_cte_sources_in_their_own_select_scope():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_cte",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_cte AS
            WITH InvoiceRows AS (
                SELECT i.Amount FROM dbo.Invoice i
            )
            SELECT r.Amount AS CteAmount
            FROM InvoiceRows r
        """,
    }])
    module = result["modules"][0]
    outer = next(p for p in module["projections"] if p["alias"] == "CteAmount")
    inner = next(p for p in module["projections"] if p["select_id"] != outer["select_id"])

    assert outer["lineage_status"] == "resolved"
    assert outer["source_tables"] == ["dbo.Invoice"]
    assert outer["source_columns"][0]["source_name"] == "Invoice"
    assert outer["source_columns"][0]["column"] == "Amount"
    assert outer["source_columns"][0]["lineage_via"] == "cte_projection"
    assert inner["lineage_status"] == "resolved"
    assert inner["source_tables"] == ["dbo.Invoice"]



def test_analyzer_matches_complete_composite_fk_to_join_evidence():
    result = analyze_module_definitions([{
        "schema_name": "reporting", "name": "vw_join", "type_desc": "VIEW",
        "definition": """
            CREATE VIEW reporting.vw_join AS
            SELECT d.Value
            FROM dbo.Detail d
            JOIN dbo.Header h
              ON d.TenantID = h.TenantID AND d.HeaderID = h.HeaderID
        """,
    }], foreign_keys=[
        {"parent_schema": "dbo", "parent_table": "Detail", "parent_column": "TenantID",
         "referenced_schema": "dbo", "referenced_table": "Header", "referenced_column": "TenantID",
         "foreign_key_name": "FK_Detail_Header", "constraint_column_id": 1,
         "is_disabled": False, "is_not_trusted": False},
        {"parent_schema": "dbo", "parent_table": "Detail", "parent_column": "HeaderID",
         "referenced_schema": "dbo", "referenced_table": "Header", "referenced_column": "HeaderID",
         "foreign_key_name": "FK_Detail_Header", "constraint_column_id": 2,
         "is_disabled": False, "is_not_trusted": False},
    ])
    join = result["modules"][0]["join_evidence"][0]
    assert join["declared_fk_match_status"] == "matched_trusted_declared_fk"
    assert join["declared_fk_evidence"] == [{
        "foreign_key_name": "FK_Detail_Header", "column_count": 2,
        "is_disabled": False, "is_not_trusted": False,
        "catalog_status": "trusted",
        "relationship_validated": False, "cardinality_validated": False,
    }]


def test_analyzer_does_not_match_partial_composite_fk_or_claim_missing_relationship():
    result = analyze_module_definitions([{
        "schema_name": "reporting", "name": "vw_partial", "type_desc": "VIEW",
        "definition": """
            CREATE VIEW reporting.vw_partial AS
            SELECT d.Value FROM dbo.Detail d JOIN dbo.Header h
              ON d.HeaderID = h.HeaderID
        """,
    }], foreign_keys=[
        {"parent_schema": "dbo", "parent_table": "Detail", "parent_column": "TenantID",
         "referenced_schema": "dbo", "referenced_table": "Header", "referenced_column": "TenantID",
         "foreign_key_name": "FK_Detail_Header", "constraint_column_id": 1},
        {"parent_schema": "dbo", "parent_table": "Detail", "parent_column": "HeaderID",
         "referenced_schema": "dbo", "referenced_table": "Header", "referenced_column": "HeaderID",
         "foreign_key_name": "FK_Detail_Header", "constraint_column_id": 2},
    ])
    join = result["modules"][0]["join_evidence"][0]
    assert join["declared_fk_evidence"] == []
    assert join["declared_fk_match_status"] == "no_declared_fk_match"
    assert join["relationship_validated"] is False


def test_analyzer_reports_untrusted_fk_without_promoting_it_to_validated_relationship():
    result = analyze_module_definitions([{
        "schema_name": "reporting", "name": "vw_untrusted", "type_desc": "VIEW",
        "definition": """
            CREATE VIEW reporting.vw_untrusted AS
            SELECT d.Value FROM dbo.Detail d JOIN dbo.Header h
              ON d.HeaderID = h.HeaderID
        """,
    }], foreign_keys=[{
        "parent_schema": "dbo", "parent_table": "Detail", "parent_column": "HeaderID",
        "referenced_schema": "dbo", "referenced_table": "Header", "referenced_column": "HeaderID",
        "foreign_key_name": "FK_Detail_Header", "constraint_column_id": 1,
        "is_disabled": False, "is_not_trusted": True,
    }])
    join = result["modules"][0]["join_evidence"][0]
    assert join["declared_fk_match_status"] == "matched_untrusted_declared_fk"
    assert join["declared_fk_evidence"][0]["catalog_status"] == "untrusted"
    assert join["declared_fk_evidence"][0]["relationship_validated"] is False


def test_analyzer_preserves_explicit_database_identity_in_join_lineage():
    result = analyze_module_definitions([{
        "schema_name": "reporting",
        "name": "vw_external_join",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW reporting.vw_external_join AS
            SELECT a.Id
            FROM ExternalDb.dbo.Header a
            JOIN dbo.Line b ON b.HeaderId = a.Id
        """,
    }])

    pair = result["modules"][0]["join_evidence"][0]["equality_pairs"][0]
    assert pair["left"]["source_database"] == ""
    assert pair["right"]["source_database"] == "ExternalDb"



def test_cte_projection_lineage_resolves_physical_join_columns_from_semantic_lab():
    from pathlib import Path
    from app.analysis.module_analyzer import analyze_module_definitions
    from app.analysis.relationship_validator import build_static_sql_join_hypotheses

    fixture = (
        Path(__file__).parent / "fixtures" / "sqlserver_semantic_lab.sql"
    ).read_text(encoding="utf-8")
    start = fixture.index("CREATE VIEW lab.vx AS")
    end = fixture.index("\nGO", start)
    view_definition = fixture[start:end]
    analysis = analyze_module_definitions([{
        "schema_name": "lab",
        "name": "vx",
        "type_desc": "VIEW",
        "definition": view_definition,
    }])
    module = analysis["modules"][0]
    assert module["parse_status"] == "parsed"

    pairs = {
        (
            (pair["left"].get("source_schema"), pair["left"].get("source_name"),
             pair["left"].get("column")),
            (pair["right"].get("source_schema"), pair["right"].get("source_name"),
             pair["right"].get("column")),
        )
        for join in module["join_evidence"]
        for pair in join["equality_pairs"]
    }
    normalized = {
        frozenset((tuple(part.casefold() for part in left),
                   tuple(part.casefold() for part in right)))
        for left, right in pairs
    }
    expected = {
        frozenset((("lab", "b29", "k6"), ("lab", "a17", "k1"))),
        frozenset((("lab", "c41", "k10"), ("lab", "a17", "k1"))),
        frozenset((("lab", "d53", "k14"), ("lab", "a17", "k2"))),
    }
    assert expected.issubset(normalized)

    derived = next(
        item for item in module["projections"]
        if item["alias"] == "derived_position"
    )
    derived_sources = {
        (item.get("source_schema"), item.get("source_name"), item.get("column"))
        for item in derived["source_columns"]
    }
    assert derived["lineage_status"] == "resolved"
    assert {
        ("lab", "b29", "k7"),
        ("lab", "b29", "k8"),
        ("lab", "d53", "k15"),
    }.issubset(derived_sources)

    identities = {
        "T1": {"schema": "lab", "table": "a17"},
        "T2": {"schema": "lab", "table": "b29"},
        "T3": {"schema": "lab", "table": "c41"},
        "T4": {"schema": "lab", "table": "d53"},
    }
    sampled = [
        {"table_id": table_id, "schema": identity["schema"],
         "table": identity["table"], "column": column, "data_type": "int",
         "values": {"1", "2", "3", "4"}}
        for table_id, identity, column in (
            ("T1", identities["T1"], "k1"),
            ("T1", identities["T1"], "k2"),
            ("T2", identities["T2"], "k6"),
            ("T3", identities["T3"], "k10"),
            ("T4", identities["T4"], "k14"),
        )
    ]
    candidates = build_static_sql_join_hypotheses(
        {"modules": [module]}, identities, sampled,
    )
    candidate_pairs = {
        frozenset((
            (item["from_table"]["table"], item["from_table"]["column"]),
            (item["to_table"]["table"], item["to_table"]["column"]),
        ))
        for item in candidates
    }
    assert {
        frozenset((("b29", "k6"), ("a17", "k1"))),
        frozenset((("c41", "k10"), ("a17", "k1"))),
        frozenset((("d53", "k14"), ("a17", "k2"))),
    }.issubset(candidate_pairs)



def test_analyzer_extracts_redacted_filter_grouping_and_having_lineage():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "p_summary",
        "type_desc": "SQL_STORED_PROCEDURE",
        "definition": """
            CREATE PROCEDURE dbo.p_summary AS
            SELECT entity_id, SUM(amount) AS total_amount
            FROM dbo.Activity
            WHERE state_code = 'OPEN' AND amount > 0
            GROUP BY entity_id
            HAVING SUM(amount) > 0
        """,
    }])
    module = result["modules"][0]
    assert module["parse_status"] == "parsed"
    clauses = {item["clause"]: item for item in module["logic_evidence"]}
    assert {"where", "group_by", "having"}.issubset(clauses)
    where = clauses["where"]
    assert "state_code" in where["expression"]
    assert "amount" in where["expression"]
    assert "OPEN" not in where["expression"]
    assert "[REDACTED_STRING_LITERAL]" in where["expression"]
    assert {item["column"] for item in where["source_columns"]} == {
        "state_code", "amount"
    }
    assert clauses["group_by"]["source_columns"][0]["column"] == "entity_id"
    assert "SUM" in clauses["having"]["expression_facts"]["aggregate_functions"]



def test_analyzer_extracts_case_decision_and_aggregate_operand_evidence():
    result = analyze_module_definitions([{
        "schema_name": "lab",
        "name": "px",
        "type_desc": "SQL_STORED_PROCEDURE",
        "definition": """
            CREATE PROCEDURE lab.px AS
            SELECT
                CASE
                    WHEN state_label = N'OPEN' AND derived_position > 0
                        THEN N'REQUIRES_ACTION'
                    WHEN state_label = N'CLOSED' OR derived_position <= 0
                        THEN N'NO_ACTION'
                    ELSE N'UNCLASSIFIED'
                END AS processing_result,
                SUM(k7 * k8) AS signed_activity
            FROM lab.b29
            GROUP BY state_label, derived_position
        """,
    }])
    module = result["modules"][0]
    decision = next(
        item for item in module["projections"]
        if item["alias"] == "processing_result"
    )["expression_facts"]
    aggregate = next(
        item for item in module["projections"]
        if item["alias"] == "signed_activity"
    )["expression_facts"]

    assert decision["case_predicate_columns"] == ["derived_position", "state_label"]
    assert len(decision["case_branch_evidence"]) == 3
    assert decision["case_branch_evidence"][0]["predicate"] == {
        "columns": ["derived_position", "state_label"],
        "comparison_operators": ["equals", "greater_than"],
        "logical_operators": ["and"],
    }
    assert decision["case_branch_evidence"][0]["result_literal_kinds"] == ["string"]
    assert aggregate["aggregate_evidence"] == [{
        "function": "SUM",
        "source_columns": ["k7", "k8"],
        "arithmetic_operators": ["multiply"],
    }]
    rendered = str(module)
    assert "REQUIRES_ACTION" not in rendered
    assert "OPEN" not in rendered
