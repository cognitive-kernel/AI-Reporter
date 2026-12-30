"""Static analysis of SQL Server module definitions.

This module never executes or evaluates SQL. It extracts bounded structural evidence
from visible definitions and keeps catalog dependencies separate.
"""
from collections import Counter
import re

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


def _safe_sql(expression, limit=500):
    """Render SQL evidence after redacting every string literal, including T-SQL N'...' nodes."""
    safe_expression = expression.copy()
    for node in list(safe_expression.walk()):
        if isinstance(node, exp.Literal) and node.is_string:
            node.replace(exp.Literal.string("[REDACTED_STRING_LITERAL]"))
        elif type(node).__name__ in {"National", "UnicodeString"}:
            node.replace(exp.Literal.string("[REDACTED_STRING_LITERAL]"))
    rendered = safe_expression.sql(dialect="tsql")
    # SQLGlot versions may render T-SQL Unicode literals through dialect nodes
    # that are not exposed as exp.Literal; redact again at the rendered boundary.
    rendered = re.sub(r"(?i)N?'(?:''|[^'])*'", "'[REDACTED_STRING_LITERAL]'", rendered)
    return rendered[:limit]


def _safe_projection_sql(projection):
    return _safe_sql(projection)


def _expression_columns(expression):
    return sorted({
        _identifier(column.name)
        for column in expression.find_all(exp.Column)
        if _identifier(column.name)
    }, key=str.casefold)


def _expression_operators(expression):
    operators = []
    for expression_type, label in (
        (exp.Add, "add"), (exp.Sub, "subtract"),
        (exp.Mul, "multiply"), (exp.Div, "divide"),
        (exp.Mod, "modulo"),
    ):
        if any(True for _ in expression.find_all(expression_type)):
            operators.append(label)
    return operators


def _predicate_facts(expression):
    comparison_types = (
        ("EQ", "equals"), ("NEQ", "not_equals"), ("GT", "greater_than"),
        ("GTE", "greater_than_or_equal"), ("LT", "less_than"),
        ("LTE", "less_than_or_equal"), ("Like", "like"),
        ("In", "in"), ("Between", "between"), ("Is", "is"),
    )
    comparisons = sorted({
        label for class_name, label in comparison_types
        if (expression_type := getattr(exp, class_name, None)) is not None
        and any(True for _ in expression.find_all(expression_type))
    })
    logical = sorted({
        label for expression_type, label in ((exp.And, "and"), (exp.Or, "or"))
        if any(True for _ in expression.find_all(expression_type))
    })
    return {
        "columns": _expression_columns(expression),
        "comparison_operators": comparisons,
        "logical_operators": logical,
    }


def _literal_kinds(expression):
    kinds = set()
    nodes = list(expression.walk())
    for node in nodes:
        if isinstance(node, exp.Literal):
            kinds.add("string" if node.is_string else "numeric")
        elif type(node).__name__ in {"National", "UnicodeString"}:
            kinds.add("string")
    if any(isinstance(node, exp.Boolean) for node in nodes):
        kinds.add("boolean")
    if any(isinstance(node, exp.Null) for node in nodes):
        kinds.add("null")
    return sorted(kinds)


def _case_branch_facts(projection):
    branches = []
    for case in projection.find_all(exp.Case):
        for branch in case.args.get("ifs") or []:
            predicate = branch.args.get("this")
            result = branch.args.get("true")
            if predicate is None or result is None:
                continue
            branches.append({
                "predicate": _predicate_facts(predicate),
                "result_columns": _expression_columns(result),
                "result_operators": _expression_operators(result),
                "result_literal_kinds": _literal_kinds(result),
            })
        default = case.args.get("default")
        if default is not None:
            branches.append({
                "default": True,
                "result_columns": _expression_columns(default),
                "result_operators": _expression_operators(default),
                "result_literal_kinds": _literal_kinds(default),
            })
        if len(branches) >= 16:
            break
    return branches[:16]


def _aggregate_facts(projection):
    aggregates = []
    for aggregate in projection.find_all(exp.AggFunc):
        aggregates.append({
            "function": _identifier(aggregate.sql_name() or aggregate.name).upper(),
            "source_columns": _expression_columns(aggregate),
            "arithmetic_operators": _expression_operators(aggregate),
        })
        if len(aggregates) >= 16:
            break
    return aggregates


def _projection_facts(projection):
    """Extract generic calculation and decision structure without exposing literals."""
    operators = _expression_operators(projection)
    columns = _expression_columns(projection)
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
    case_branches = _case_branch_facts(projection)
    return {
        "referenced_columns": columns,
        "arithmetic_operators": operators,
        "aggregate_functions": aggregate_names,
        "aggregate_evidence": _aggregate_facts(projection),
        "case_branch_evidence": case_branches,
        "case_predicate_columns": sorted({
            column
            for branch in case_branches
            for column in (branch.get("predicate") or {}).get("columns", [])
        }, key=str.casefold),
        "functions": functions[:30],
        "contains_case_expression": bool(case_branches),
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


def _direct_source_nodes(select):
    """Return only this SELECT's direct FROM/JOIN sources, never nested sources."""
    sources = []
    from_clause = select.args.get("from_")
    if from_clause is not None:
        source = from_clause.this
        if source is not None:
            sources.append(("from", source, None))
    for join in select.args.get("joins") or []:
        source = join.this
        if source is not None:
            sources.append(("join", source, join))
    return sources


def _source_identity(source):
    if isinstance(source, exp.Table):
        return {
            "name": _identifier(source.name),
            "schema": _identifier(source.db),
            "database": _identifier(source.catalog),
            "qualified_name": _qualified_table(source),
            "alias": _identifier(source.alias_or_name),
            "source_type": "table",
        }
    return {
        "name": _identifier(source.alias_or_name),
        "schema": "",
        "database": "",
        "qualified_name": "",
        "alias": _identifier(source.alias_or_name),
        "source_type": "derived_or_unresolved",
    }


def _select_scope(select, select_id, cte_names):
    """Build alias resolution for direct sources in one SELECT scope."""
    sources = []
    aliases = {}
    ambiguous_aliases = set()
    for position, (role, source, _join) in enumerate(_direct_source_nodes(select)):
        identity = _source_identity(source)
        identity["source_id"] = f"{select_id}:source:{position}"
        identity["source_role"] = role
        sources.append(identity)
        alias = identity["alias"].casefold()
        table_name = identity["name"].casefold()
        for key in {alias, table_name} - {""}:
            previous = aliases.get(key)
            if previous is not None and previous["source_id"] != identity["source_id"]:
                ambiguous_aliases.add(key)
            else:
                aliases[key] = identity
    for source in sources:
        if source["source_type"] == "table" and source["name"].casefold() in cte_names:
            source["source_type"] = "cte_reference"
            source["qualified_name"] = ""
    return sources, aliases, ambiguous_aliases


def _column_owner(column, projection, owner_select):
    """Reject columns nested under another SELECT; their lineage belongs there."""
    if column is projection:
        return True
    node = column.parent
    while node is not None and node is not projection:
        if isinstance(node, exp.Select) and node is not owner_select:
            return False
        node = node.parent
    return True


def _resolve_column(column, sources, aliases, ambiguous_aliases):
    qualifier = _identifier(column.table).casefold()
    if qualifier:
        if qualifier in ambiguous_aliases:
            return {"status": "ambiguous", "source": None, "qualifier": qualifier}
        source = aliases.get(qualifier)
        if source is None or source["source_type"] != "table":
            return {"status": "unresolved", "source": None, "qualifier": qualifier}
        return {"status": "resolved", "source": source, "qualifier": qualifier}

    physical_sources = [
        source for source in sources if source["source_type"] == "table"
    ]
    if len(physical_sources) == 1 and len(sources) == 1:
        return {
            "status": "resolved",
            "source": physical_sources[0],
            "qualifier": "",
        }
    if len(sources) > 1:
        return {"status": "unresolved", "source": None, "qualifier": ""}
    return {"status": "unresolved", "source": None, "qualifier": ""}


def _column_lineage(column, sources, aliases, ambiguous_aliases):
    resolution = _resolve_column(column, sources, aliases, ambiguous_aliases)
    source = resolution["source"]
    return {
        "column": _identifier(column.name),
        "qualifier": _identifier(column.table),
        "source_id": source["source_id"] if source else None,
        "source_table": source["qualified_name"] if source else None,
        "source_schema": source["schema"] if source else None,
        "source_database": source["database"] if source else None,
        "source_name": source["name"] if source else None,
        "status": resolution["status"],
    }


def _column_lineages_with_ctes(column, sources, aliases, ambiguous_aliases, cte_lineage):
    """Resolve a CTE output column to all underlying physical source columns."""
    qualifier = _identifier(column.table).casefold()
    source = aliases.get(qualifier) if qualifier else None
    if source and source.get("source_type") == "cte_reference":
        mapped = (cte_lineage or {}).get((
            str(source.get("name") or "").casefold(),
            _identifier(column.name).casefold(),
        ))
        if mapped:
            if isinstance(mapped, dict):
                mapped = [mapped]
            return [
                {
                    **item,
                    "column": item.get("column") or _identifier(column.name),
                    "qualifier": qualifier,
                    "status": "resolved",
                    "lineage_via": "cte_projection",
                }
                for item in mapped
            ]
    return [_column_lineage(column, sources, aliases, ambiguous_aliases)]


def _build_cte_column_lineage(statement, cte_names):
    """Trace simple CTE output columns to physical table columns."""
    lineage = {}
    for index, cte in enumerate(statement.find_all(exp.CTE), start=1):
        query = cte.this
        if isinstance(query, exp.Subquery):
            query = query.this
        if not isinstance(query, exp.Select):
            selects = list(query.find_all(exp.Select)) if isinstance(query, exp.Expression) else []
            if not selects:
                continue
            query = selects[0]
        select_id = f"cte:{index}"
        sources, aliases, ambiguous_aliases = _select_scope(
            query, select_id, cte_names
        )
        cte_name = _identifier(cte.alias_or_name).casefold()
        if not cte_name:
            continue
        for projection in query.expressions:
            alias = _identifier(projection.alias_or_name).casefold()
            if not alias:
                continue
            projected = _projection_lineage(
                projection, query, select_id, sources, aliases,
                ambiguous_aliases, [], cte_lineage=lineage,
            )
            source_columns = projected.get("source_columns") or []
            if projected.get("lineage_status") == "resolved" and source_columns:
                lineage[(cte_name, alias)] = source_columns
    return lineage


def _join_evidence(select, select_id, sources, aliases, ambiguous_aliases, cte_lineage=None):
    evidence = []
    joins = select.args.get("joins") or []
    source_by_alias = {
        source["alias"].casefold(): source
        for source in sources if source["alias"]
    }
    for index, join in enumerate(joins):
        target = join.this
        target_identity = _source_identity(target)
        target_alias = target_identity["alias"].casefold()
        condition = join.args.get("on")
        pairs = []
        if condition is not None:
            for equality in condition.find_all(exp.EQ):
                left, right = equality.this, equality.expression
                if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
                    continue
                left_lineage = _column_lineages_with_ctes(
                    left, sources, aliases, ambiguous_aliases, cte_lineage
                )
                right_lineage = _column_lineages_with_ctes(
                    right, sources, aliases, ambiguous_aliases, cte_lineage
                )
                if (
                    len(left_lineage) == 1 and len(right_lineage) == 1
                    and left_lineage[0]["status"] == "resolved"
                    and right_lineage[0]["status"] == "resolved"
                    and left_lineage[0]["source_id"] != right_lineage[0]["source_id"]
                ):
                    pairs.append({
                        "left": left_lineage[0],
                        "right": right_lineage[0],
                    })
        side = _identifier(join.args.get("side")).upper()
        kind = _identifier(join.args.get("kind")).upper()
        method = _identifier(join.args.get("method")).upper()
        join_type = " ".join(part for part in (side, kind, method) if part) or "UNSPECIFIED"
        evidence.append({
            "select_id": select_id,
            "join_index": index,
            "join_type": join_type,
            "target_table": target_identity["qualified_name"] or None,
            "target_alias": target_identity["alias"],
            "target_source_id": source_by_alias.get(target_alias, {}).get("source_id"),
            "condition": _safe_sql(condition) if condition is not None else None,
            "equality_pairs": pairs,
            "relationship_validated": False,
            "cardinality_validated": False,
        })
    return evidence


def _projection_lineage(projection, owner_select, select_id, sources, aliases, ambiguous_aliases, join_path, cte_lineage=None):
    columns = [
        column for column in projection.find_all(exp.Column)
        if _column_owner(column, projection, owner_select)
    ]
    lineage = []
    for column in columns:
        lineage.extend(_column_lineages_with_ctes(
            column, sources, aliases, ambiguous_aliases, cte_lineage
        ))
    statuses = {item["status"] for item in lineage}
    if not lineage:
        status = "no_column_lineage"
    elif statuses == {"resolved"}:
        status = "resolved"
    elif "ambiguous" in statuses:
        status = "ambiguous"
    else:
        status = "unresolved"
    source_ids = list(dict.fromkeys(
        item["source_id"] for item in lineage if item["source_id"]
    ))
    source_tables = list(dict.fromkeys(
        item["source_table"] for item in lineage if item["source_table"]
    ))
    return {
        "select_id": select_id,
        "source_tables": source_tables,
        "source_columns": lineage,
        "join_path": join_path if len(source_ids) > 1 else [],
        "lineage_status": status,
    }





def _logic_clause_lineage(expression, clause, owner_select, select_id,
                          sources, aliases, ambiguous_aliases, cte_lineage=None):
    """Expose redacted filter/grouping logic with physical column lineage."""
    lineage = _projection_lineage(
        expression, owner_select, select_id, sources, aliases,
        ambiguous_aliases, [], cte_lineage=cte_lineage,
    )
    return {
        "select_id": select_id,
        "clause": clause,
        "expression": _safe_sql(expression),
        "expression_facts": _projection_facts(expression),
        "source_tables": lineage["source_tables"],
        "source_columns": lineage["source_columns"],
        "lineage_status": lineage["lineage_status"],
    }


def _declared_fk_evidence(join_evidence, foreign_keys):
    """Match complete FK column sets to AST equality pairs without inferring FKs."""
    grouped = {}
    for row in foreign_keys or []:
        if not isinstance(row, dict):
            continue
        name = _identifier(row.get("foreign_key_name"))
        parent = (
            _identifier(row.get("parent_schema")).casefold(),
            _identifier(row.get("parent_table")).casefold(),
        )
        referenced = (
            _identifier(row.get("referenced_schema")).casefold(),
            _identifier(row.get("referenced_table")).casefold(),
        )
        parent_column = _identifier(row.get("parent_column")).casefold()
        referenced_column = _identifier(row.get("referenced_column")).casefold()
        ordinal = row.get("constraint_column_id")
        if not name or not all(parent) or not all(referenced) or not parent_column or not referenced_column:
            continue
        key = (parent, referenced, name.casefold())
        entry = grouped.setdefault(key, {
            "foreign_key_name": name,
            "parent": parent,
            "referenced": referenced,
            "columns": [],
            "is_disabled": False,
            "is_not_trusted": False,
        })
        entry["columns"].append((ordinal, parent_column, referenced_column))
        entry["is_disabled"] = entry["is_disabled"] or bool(row.get("is_disabled"))
        entry["is_not_trusted"] = entry["is_not_trusted"] or bool(row.get("is_not_trusted"))

    for join in join_evidence or []:
        observed = set()
        for pair in join.get("equality_pairs") or []:
            left, right = pair.get("left") or {}, pair.get("right") or {}
            left_identity = (
                str(left.get("source_schema") or "").casefold(),
                str(left.get("source_name") or "").casefold(),
                str(left.get("column") or "").casefold(),
            )
            right_identity = (
                str(right.get("source_schema") or "").casefold(),
                str(right.get("source_name") or "").casefold(),
                str(right.get("column") or "").casefold(),
            )
            if all(left_identity) and all(right_identity):
                observed.add(frozenset((left_identity, right_identity)))

        matches = []
        for entry in grouped.values():
            expected = set()
            for _ordinal, parent_column, referenced_column in entry["columns"]:
                parent = (*entry["parent"], parent_column)
                referenced = (*entry["referenced"], referenced_column)
                expected.add(frozenset((parent, referenced)))
            if expected and expected.issubset(observed):
                matches.append({
                    "foreign_key_name": entry["foreign_key_name"],
                    "column_count": len(expected),
                    "is_disabled": entry["is_disabled"],
                    "is_not_trusted": entry["is_not_trusted"],
                    "catalog_status": (
                        "disabled" if entry["is_disabled"]
                        else "untrusted" if entry["is_not_trusted"]
                        else "trusted"
                    ),
                    "relationship_validated": False,
                    "cardinality_validated": False,
                })
        join["declared_fk_evidence"] = matches
        join["declared_fk_match_status"] = (
            "matched_trusted_declared_fk"
            if any(item["catalog_status"] == "trusted" for item in matches)
            else "matched_untrusted_declared_fk" if matches
            else "no_declared_fk_match"
        )


def analyze_module_definitions(modules, dependencies=None, foreign_keys=None):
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
            "logic_evidence": [],
            "join_evidence": [],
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
            statements = [
                statement for statement in sqlglot.parse(definition, read="tsql")
                if statement
            ]
        except (sqlglot.errors.ParseError, ValueError) as exc:
            item["parse_status"] = "failed"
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
        logic_evidence = []
        join_evidence = []
        select_sequence = 0

        for statement in statements:
            create_target = statement.args.get("this")
            if isinstance(create_target, exp.Schema):
                create_target = create_target.this
            target_key = (
                _qualified_table(create_target).casefold()
                if isinstance(create_target, exp.Table) else None
            )
            cte_names = {
                _identifier(cte.alias_or_name).casefold()
                for cte in statement.find_all(exp.CTE)
            }
            cte_lineage = _build_cte_column_lineage(statement, cte_names)
            selects = list(statement.find_all(exp.Select))
            item["select_count"] += len(selects)

            for select in selects:
                select_sequence += 1
                select_id = f"select:{select_sequence}"
                sources, aliases, ambiguous_aliases = _select_scope(
                    select, select_id, cte_names
                )
                joins = _join_evidence(
                    select, select_id, sources, aliases, ambiguous_aliases,
                    cte_lineage=cte_lineage,
                )
                join_evidence.extend(joins)
                item["join_count"] += len(select.args.get("joins") or [])
                join_path = [
                    source["source_id"] for source in sources
                    if source["source_type"] == "table"
                ]

                for projection in select.expressions:
                    alias = (
                        projection.alias_or_name
                        if isinstance(projection, exp.Expression) else ""
                    )
                    lineage = _projection_lineage(
                        projection, select, select_id, sources, aliases,
                        ambiguous_aliases, join_path,
                        cte_lineage=cte_lineage,
                    )
                    projections.append({
                        "alias": _identifier(alias),
                        "expression": _safe_projection_sql(projection),
                        "expression_facts": _projection_facts(projection),
                        **lineage,
                    })

                for clause_key, clause_label in (
                    ("where", "where"),
                    ("group", "group_by"),
                    ("having", "having"),
                    ("order", "order_by"),
                ):
                    clause_node = select.args.get(clause_key)
                    if clause_node is None:
                        continue
                    clause_expressions = (
                        clause_node.expressions
                        if isinstance(clause_node, exp.Group)
                        else [clause_node]
                    )
                    for clause_expression in clause_expressions:
                        logic_evidence.append(_logic_clause_lineage(
                            clause_expression, clause_label, select, select_id,
                            sources, aliases, ambiguous_aliases,
                            cte_lineage=cte_lineage,
                        ))

            for table in statement.find_all(exp.Table):
                table_name = _identifier(table.name)
                if not table_name or table_name.casefold() in cte_names:
                    continue
                qualified = _qualified_table(table)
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

        item["tables"] = sorted(
            table_refs.values(), key=lambda value: value["qualified_name"].casefold()
        )
        item["columns"] = sorted(
            column_refs.values(),
            key=lambda value: (value["table"].casefold(), value["name"].casefold()),
        )
        item["functions"] = sorted(function_names, key=str.casefold)
        item["projections"] = projections[:200]
        item["logic_evidence"] = logic_evidence[:300]
        _declared_fk_evidence(join_evidence, foreign_keys)
        item["join_evidence"] = join_evidence[:200]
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
            "Join equality pairs are syntactic evidence only. A complete match to SQL Server FK catalog rows is reported separately; even a trusted declared FK does not prove business meaning or global data cardinality.",
            "Unqualified columns in multi-source SELECT scopes remain unresolved; no table ownership is guessed.",
            "Derived tables, CTEs and nested SELECT scopes are not promoted to physical-table lineage without independent resolution.",
            "Definitions are parsed but never executed.",
        ],
    }
