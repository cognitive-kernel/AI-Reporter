"""Fail-closed validation of SQL query references against a database snapshot."""
import sqlglot
from sqlglot import exp


class UnknownDatabaseReference(ValueError):
    """Raised when a generated query references an object outside the snapshot."""


def _key(schema, name):
    return (str(schema or "").casefold(), str(name or "").casefold())


def _catalog_objects(snapshot):
    catalog = (snapshot.get("catalog") or {}) if isinstance(snapshot, dict) else {}
    objects = {}
    for item in catalog.get("table_details", []):
        schema, name = item.get("schema_name"), item.get("table_name")
        if schema and name:
            objects[_key(schema, name)] = {
                "schema": str(schema), "name": str(name), "kind": "table",
            }
    for item in catalog.get("objects") or []:
        if not isinstance(item, dict) or item.get("is_ms_shipped"):
            continue
        type_code = str(item.get("type") or "").upper()
        type_desc = str(item.get("type_desc") or "").upper()
        if type_code not in {"U", "V"} and type_desc not in {
            "USER_TABLE", "VIEW",
        }:
            continue
        schema, name = item.get("schema_name"), item.get("name")
        if schema and name:
            kind = "view" if type_code == "V" or type_desc == "VIEW" else "table"
            objects.setdefault(_key(schema, name), {
                "schema": str(schema), "name": str(name), "kind": kind,
            })

    columns = {}
    for item in catalog.get("columns", []):
        schema = item.get("schema_name")
        table = item.get("object_name")
        column = item.get("column_name")
        if schema and table and column:
            columns.setdefault(_key(schema, table), set()).add(str(column).casefold())
    return objects, columns


def _catalog_function_names(snapshot):
    catalog = snapshot.get("catalog", {}) if isinstance(snapshot, dict) else {}
    names = set()
    function_types = {"FN", "IF", "TF", "FS", "FT", "AF"}
    for item in catalog.get("objects", []):
        if item.get("is_ms_shipped"):
            continue
        type_code = str(item.get("type") or "").upper()
        type_desc = str(item.get("type_desc") or "").upper()
        if type_code in function_types or "FUNCTION" in type_desc:
            name = str(item.get("name") or "").strip().casefold()
            if name:
                names.add(name)
    return names


def validate_query_references(sql, snapshot):
    """Validate all base table and resolvable column names against the saved catalog."""
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item is not None]
    except (sqlglot.errors.ParseError, ValueError) as exc:
        raise UnknownDatabaseReference("SQL references could not be validated") from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        raise UnknownDatabaseReference("Exactly one query is required for catalog validation")

    objects, columns = _catalog_objects(snapshot)
    user_defined_functions = _catalog_function_names(snapshot)
    tree = statements[0]
    for function in tree.find_all(exp.Func):
        function_name = str(getattr(function, "name", "") or "").strip().casefold()
        if function_name in user_defined_functions:
            raise UnknownDatabaseReference(
                "Execution of user-defined SQL functions is prohibited"
            )
    cte_names = {
        str(cte.alias_or_name).casefold()
        for cte in tree.find_all(exp.CTE) if cte.alias_or_name
    }
    by_name = {}
    for identity, item in objects.items():
        by_name.setdefault(identity[1], []).append((identity, item))

    aliases = {}
    for cte in tree.find_all(exp.CTE):
        cte_name = str(cte.alias_or_name or "").casefold()
        if cte_name:
            names = {
                str(expression.alias_or_name).casefold()
                for select in cte.this.find_all(exp.Select)
                for expression in select.expressions
                if expression.alias_or_name
            }
            explicit_names = getattr(cte, "alias_column_names", None) or []
            if explicit_names:
                names = {str(name).casefold() for name in explicit_names}
            aliases[cte_name] = (None, {"kind": "derived", "columns": names})

    for subquery in tree.find_all(exp.Subquery):
        alias = str(subquery.alias_or_name or "").casefold()
        if alias:
            names = {
                str(expression.alias_or_name).casefold()
                for select in subquery.this.find_all(exp.Select)
                for expression in select.expressions
                if expression.alias_or_name
            }
            aliases[alias] = (None, {"kind": "derived", "columns": names})

    referenced = []
    for table in tree.find_all(exp.Table):
        name = str(table.name or "").strip()
        if not name or name.casefold() in cte_names:
            continue
        schema = str(table.db or "").strip()
        if schema:
            identity = _key(schema, name)
            item = objects.get(identity)
        else:
            matches = by_name.get(name.casefold(), [])
            item = matches[0][1] if len(matches) == 1 else None
            identity = matches[0][0] if len(matches) == 1 else None
        if item is None or identity is None:
            raise UnknownDatabaseReference(
                f"Table or view is not present in the scanned catalog: {name}"
            )
        alias = str(table.alias_or_name or name).casefold()
        aliases[alias] = (identity, item)
        aliases.setdefault(name.casefold(), (identity, item))
        referenced.append(identity)

    for column in tree.find_all(exp.Column):
        name = str(column.name or "").strip()
        if not name or name == "*":
            continue
        qualifier = str(column.table or "").casefold()
        if not qualifier:
            order = column.find_ancestor(exp.Order)
            select = order.find_ancestor(exp.Select) if order is not None else None
            if select is not None:
                aliases_in_select = {
                    alias.name.casefold()
                    for expression in select.expressions
                    for alias in [expression.args.get("alias")]
                    if isinstance(alias, exp.Identifier) and alias.name
                }
                if name.casefold() in aliases_in_select:
                    continue

        if qualifier:
            target = aliases.get(qualifier)
            if target is None:
                # A three-part column may specify schema.table.column.
                target = aliases.get(str(column.table or "").casefold())
            if target is None:
                raise UnknownDatabaseReference(
                    f"Column qualifier is not a referenced catalog object: {qualifier}"
                )
            identity, item = target
            if item.get("kind") == "derived":
                if name.casefold() not in item.get("columns", set()):
                    raise UnknownDatabaseReference(
                        f"Column is not present in derived query output: {qualifier}.{name}"
                    )
                continue
            available = columns.get(identity, set())
            if name.casefold() not in available:
                raise UnknownDatabaseReference(
                    f"Column is not present in the scanned catalog: "
                    f"{item['schema']}.{item['name']}.{name}"
                )
            continue

        if not referenced:
            raise UnknownDatabaseReference(
                f"Unqualified column cannot be validated without a referenced catalog object: {name}"
            )
        if not any(name.casefold() in columns.get(identity, set())
                   for identity in set(referenced)):
            raise UnknownDatabaseReference(
                f"Unqualified column is not present on any referenced table: {name}"
            )

    return sql
