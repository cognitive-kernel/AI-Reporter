"""Static analysis of SQL Server module definitions.

This module never executes or evaluates SQL. It extracts structural evidence from
visible definitions with SQLGlot and keeps catalog dependencies separate.
"""
from collections import Counter

import sqlglot
from sqlglot import exp


def _identifier(value):
    return str(value).strip() if value is not None else ""


def _object_key(schema, name):
    return (_identifier(schema).casefold(), _identifier(name).casefold())


def _qualified_table(table):
    parts = [
        _identifier(table.catalog),
        _identifier(table.db),
        _identifier(table.name),
    ]
    return ".".join(part for part in parts if part)


def _safe_projection_sql(projection):
    """Render a projection without disclosing hard-coded string literals."""
    safe_projection = projection.copy()
    for literal in safe_projection.find_all(exp.Literal):
        if literal.is_string:
            literal.replace(exp.Literal.string("[REDACTED_STRING_LITERAL]"))
    return safe_projection.sql(dialect="tsql")[:500]


def _projection_facts(projection):
    """Extract formula structure without assigning business meaning."""
    operators = []
    for expression_type, label in (
        (exp.Add, "add"), (exp.Sub, "subtract"),
        (exp.Mul, "multiply"), (exp.Div, "divide"),
        (exp.Mod, "modulo"),
    ):
        if any(True for _ in projection.find_all(expression_type)):
            operators.append(label)

    columns = sorted({
        _identifier(column.name)
        for column in projection.find_all(exp.Column)
        if _identifier(column.name)
    }, key=str.casefold)
    aggregate_names = sorted({
        _identifier(function.sql_name() or function.name).upper()
        for function in projection.find_all(exp.AggFunc)
        if _identifier(function.sql_name() or function.name)
    })
    functions = sorted({
        _identifier(function.sql_name() or function.name).upper()
        for function in projection.find_all(exp.Func)
        if _identifier(function.sql_name() or function.name)
    })
    return {
        "referenced_columns": columns,
        "arithmetic_operators": operators,
        "aggregate_functions": aggregate_names,
        "functions": functions[:30],
        "contains_case_expression": any(
            True for _ in projection.find_all(exp.Case)
        ),
        "contains_cast": any(
            True for _ in projection.find_all(exp.Cast)
        ),
        "formula_candidate": bool(operators or aggregate_names),
        "business_meaning_validated": False,
    }


def _dependency_index(dependencies):
    index = {}
    for item in dependencies or []:
        key = _object_key(item.get("referencing_schema"), item.get("referencing_object"))
        if key == ("", ""):
            continue
        index.setdefault(key, []).append({
            "schema": item.get("referenced_schema_name"),
            "object": item.get("referenced_entity_name"),
            "database": item.get("referenced_database_name"),
            "server": item.get("referenced_server_name"),
            "is_ambiguous": bool(item.get("is_ambiguous")),
            "is_caller_dependent": bool(item.get("is_caller_dependent")),
            "is_schema_bound": bool(item.get("is_schema_bound_reference")),
        })
    return index


def analyze_module_definitions(modules, dependencies=None):
    """Return bounded AST evidence for each visible SQL module definition."""
    dependency_index = _dependency_index(dependencies)
    analyzed = []
    totals = Counter()

    for module in modules or []:
        schema = _identifier(module.get("schema_name"))
        name = _identifier(module.get("name"))
        type_desc = _identifier(module.get("type_desc"))
        definition = module.get("definition")
        item = {
            "schema": schema,
            "name": name,
            "type_desc": type_desc,
            "definition_status": "visible" if definition else "hidden_or_empty",
            "parse_status": "not_attempted",
            "statement_count": 0,
            "select_count": 0,
            "join_count": 0,
            "tables": [],
            "columns": [],
            "functions": [],
            "projections": [],
            "catalog_dependencies": dependency_index.get(_object_key(schema, name), []),
            "parse_error": None,
        }
        totals["modules"] += 1
        totals["catalog_dependencies"] += len(item["catalog_dependencies"])

        if not isinstance(definition, str) or not definition.strip():
            totals["definitions_hidden_or_empty"] += 1
            analyzed.append(item)
            continue

        try:
            statements = [statement for statement in sqlglot.parse(definition, read="tsql") if statement]
        except (sqlglot.errors.ParseError, ValueError) as exc:
            item["parse_status"] = "failed"
            # Parser diagnostics may embed source fragments and string literals.
            item["parse_error"] = type(exc).__name__
            totals["parse_failures"] += 1
            analyzed.append(item)
            continue

        item["parse_status"] = "parsed"
        item["statement_count"] = len(statements)
        table_refs = {}
        column_refs = {}
        function_names = set()
        projections = []
        cte_names = set()

        for statement in statements:
            # A CREATE VIEW target is a definition target, not a source reference.
            create_target = statement.args.get("this")
            if isinstance(create_target, exp.Schema):
                create_target = create_target.this
            target_key = (
                _qualified_table(create_target).casefold()
                if isinstance(create_target, exp.Table) else None
            )

            for cte in statement.find_all(exp.CTE):
                cte_names.add(_identifier(cte.alias_or_name).casefold())

            selects = list(statement.find_all(exp.Select))
            item["select_count"] += len(selects)
            for select in selects:
                for _join in select.args.get("joins") or []:
                    item["join_count"] += 1
                for projection in select.expressions:
                    alias = projection.alias_or_name if isinstance(projection, exp.Expression) else ""
                    projections.append({
                        "alias": _identifier(alias),
                        "expression": _safe_projection_sql(projection),
                        "expression_facts": _projection_facts(projection),
                    })

            for table in statement.find_all(exp.Table):
                table_name = _identifier(table.name)
                if not table_name or table_name.casefold() in cte_names:
                    continue
                qualified = _qualified_table(table)
                # Exclude the module's own CREATE target for procedures as well
                # as views. SQLGlot represents T-SQL CREATE targets differently
                # across module types, so also compare against catalog identity.
                is_module_target = (
                    table_name.casefold() == name.casefold()
                    and _identifier(table.db).casefold() == schema.casefold()
                )
                if is_module_target or (target_key and qualified.casefold() == target_key):
                    continue
                table_refs[qualified.casefold()] = {
                    "name": table_name,
                    "schema": _identifier(table.db),
                    "database": _identifier(table.catalog),
                    "qualified_name": qualified,
                }

            for column in statement.find_all(exp.Column):
                column_name = _identifier(column.name)
                if not column_name:
                    continue
                key = (
                    _identifier(column.catalog).casefold(),
                    _identifier(column.db).casefold(),
                    _identifier(column.table).casefold(),
                    column_name.casefold(),
                )
                column_refs[key] = {
                    "name": column_name,
                    "table": _identifier(column.table),
                    "schema": _identifier(column.db),
                    "database": _identifier(column.catalog),
                }

            for function in statement.find_all(exp.Func):
                function_name = _identifier(function.sql_name() or function.name)
                if function_name:
                    function_names.add(function_name)

        item["tables"] = sorted(table_refs.values(), key=lambda value: value["qualified_name"].casefold())
        item["columns"] = sorted(
            column_refs.values(),
            key=lambda value: (value["table"].casefold(), value["name"].casefold()),
        )
        item["functions"] = sorted(function_names, key=str.casefold)
        item["projections"] = projections[:200]
        totals["parsed_modules"] += 1
        totals["tables_referenced"] += len(item["tables"])
        totals["columns_referenced"] += len(item["columns"])
        totals["select_statements"] += item["select_count"]
        totals["joins"] += item["join_count"]
        analyzed.append(item)

    return {
        "summary": {
            "module_count": totals["modules"],
            "parsed_module_count": totals["parsed_modules"],
            "hidden_or_empty_definition_count": totals["definitions_hidden_or_empty"],
            "parse_failure_count": totals["parse_failures"],
            "catalog_dependency_count": totals["catalog_dependencies"],
            "table_reference_count": totals["tables_referenced"],
            "column_reference_count": totals["columns_referenced"],
            "select_statement_count": totals["select_statements"],
            "join_count": totals["joins"],
        },
        "modules": analyzed,
        "limitations": [
            "Static AST references are evidence from visible SQL text, not proof that a query returns business data.",
            "Dynamic SQL, runtime-generated object names, encrypted definitions and unresolved synonyms may not be fully discoverable.",
            "Catalog dependencies are reported separately from AST references; neither is treated as a foreign-key relationship.",
            "Definitions are parsed but never executed.",
        ],
    }
