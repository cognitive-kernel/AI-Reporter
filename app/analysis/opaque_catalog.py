"""Opaque identifiers for model-facing database context."""
from __future__ import annotations

import re

import sqlglot
from sqlglot import exp


class OpaqueCatalogError(ValueError):
    """Raised when an opaque SQL reference cannot be restored safely."""


class OpaqueCatalog:
    def __init__(self, snapshot):
        catalog = (snapshot or {}).get("catalog") or {}
        self._columns = [
            item for item in (catalog.get("columns") or []) if isinstance(item, dict)
        ]
        self._objects = {}
        queryable_objects = (
            (catalog.get("table_details") or [])
            + (catalog.get("view_details") or [])
            + [
                item for item in (catalog.get("objects") or [])
                if isinstance(item, dict)
                and str(item.get("type") or item.get("type_desc") or "").strip().upper()
                in {"U", "V", "USER_TABLE", "VIEW"}
            ]
        )
        for item in queryable_objects:
            if not isinstance(item, dict) or item.get("is_ms_shipped"):
                continue
            schema = str(item.get("schema_name") or "")
            name = str(item.get("table_name") or item.get("name") or "")
            if schema and name:
                self._objects[(schema.casefold(), name.casefold())] = (schema, name)

        identifiers = set()
        for schema, name in self._objects.values():
            identifiers.update((schema, name))
        # Keep every visible object name opaque, including non-queryable modules.
        for item in catalog.get("objects") or []:
            if not isinstance(item, dict) or item.get("is_ms_shipped"):
                continue
            schema = str(item.get("schema_name") or "")
            name = str(item.get("name") or item.get("table_name") or "")
            if schema and name:
                identifiers.update((schema, name))
        for item in self._columns:
            name = str(item.get("column_name") or "")
            if name:
                identifiers.add(name)
        for collection, fields in (
            ("procedure_result_columns", ("schema_name", "object_name", "column_name")),
            ("function_signatures", ("schema_name", "object_name", "parameter_name")),
        ):
            for item in catalog.get(collection) or []:
                if not isinstance(item, dict):
                    continue
                identifiers.update(
                    str(item[field]) for field in fields if item.get(field)
                )
        # Module AST analysis may reference cross-database objects that are not
        # present in the current database catalog; keep those names opaque too.
        module_analysis = (snapshot or {}).get("module_analysis") or {}
        for module in module_analysis.get("modules") or []:
            if not isinstance(module, dict):
                continue
            for field in ("schema", "name"):
                if module.get(field):
                    identifiers.add(str(module[field]))
            for collection in ("tables", "columns", "catalog_dependencies"):
                for reference in module.get(collection) or []:
                    if not isinstance(reference, dict):
                        continue
                    for field in (
                        "schema", "database", "name", "table", "column",
                        "qualified_name", "referenced_schema", "referenced_name",
                    ):
                        if reference.get(field):
                            identifiers.add(str(reference[field]))
            for projection in module.get("projections") or []:
                if not isinstance(projection, dict):
                    continue
                alias = str(projection.get("alias") or "")
                if len(alias) >= 3:
                    identifiers.add(alias)
                for reference in projection.get("source_columns") or []:
                    if isinstance(reference, dict):
                        for field in ("schema", "database", "table", "column", "name"):
                            if reference.get(field):
                                identifiers.add(str(reference[field]))
            for join in module.get("join_evidence") or []:
                if not isinstance(join, dict):
                    continue
                for field in ("target_table", "source_table"):
                    if join.get(field):
                        identifiers.add(str(join[field]))

        database_metadata = catalog.get("database")
        database = (
            database_metadata.get("name")
            if isinstance(database_metadata, dict) else None
        )
        if database:
            identifiers.add(str(database))

        canonical = {}
        for value in sorted(identifiers, key=lambda item: (item.casefold(), item)):
            canonical.setdefault(value.casefold(), value)
        ordered = sorted(canonical.values(), key=lambda item: item.casefold())
        self.identifier_to_id = {
            value: f"O{index:05d}" for index, value in enumerate(ordered, start=1)
        }
        self._identifier_id_by_fold = {
            value.casefold(): opaque
            for value, opaque in self.identifier_to_id.items()
        }
        self.id_to_identifier = {
            opaque.casefold(): value for value, opaque in self.identifier_to_id.items()
        }
        self.table_to_id = {
            identity: self._identifier_id_by_fold[name.casefold()]
            for identity, (_, name) in self._objects.items()
        }
        self.column_to_id = {}
        self._columns_by_table = {}
        for item in self._columns:
            schema = str(item.get("schema_name") or "")
            table = str(item.get("object_name") or item.get("table_name") or "")
            column = str(item.get("column_name") or "")
            identity = (schema.casefold(), table.casefold())
            if identity in self._objects and column:
                self.column_to_id[(*identity, column.casefold())] = (
                    self._identifier_id_by_fold[column.casefold()]
                )
                self._columns_by_table.setdefault(identity, set()).add(column.casefold())

        replacements = sorted(
            self.identifier_to_id.items(), key=lambda item: len(item[0]), reverse=True
        )
        self._replacement_pattern = (
            re.compile(
                r"(?<![\w])("
                + "|".join(re.escape(name) for name, _ in replacements)
                + r")(?![\w])",
                re.IGNORECASE,
            )
            if replacements
            else None
        )
        self._replacement_lookup = {
            name.casefold(): opaque for name, opaque in replacements
        }
        reverse = sorted(
            ((opaque, name) for name, opaque in replacements),
            key=lambda item: len(item[0]),
            reverse=True,
        )
        self._reverse_pattern = (
            re.compile(
                r"(?<![\w])("
                + "|".join(re.escape(opaque) for opaque, _ in reverse)
                + r")(?![\w])",
                re.IGNORECASE,
            )
            if reverse
            else None
        )
        self._reverse_lookup = {
            opaque.casefold(): name for opaque, name in reverse
        }

    def anonymize(self, value):
        """Recursively replace catalog identifiers in model-bound payloads."""
        if isinstance(value, dict):
            return {
                self.anonymize(key) if isinstance(key, str) else key: self.anonymize(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self.anonymize(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.anonymize(item) for item in value)
        if isinstance(value, str) and self._replacement_pattern:
            return self._replacement_pattern.sub(
                lambda match: self._replacement_lookup[match.group(0).casefold()],
                value,
            )
        return value

    def restore_text(self, value):
        """Restore opaque references in user-facing model prose."""
        if not isinstance(value, str) or not self._reverse_pattern:
            return value
        return self._reverse_pattern.sub(
            lambda match: self._reverse_lookup[match.group(0).casefold()],
            value,
        )

    def restore_sql(self, sql):
        """Restore opaque identifiers and prove their table/column scope locally."""
        try:
            statements = [
                item for item in sqlglot.parse(sql, read="tsql") if item is not None
            ]
        except (sqlglot.errors.ParseError, ValueError) as exc:
            raise OpaqueCatalogError("Opaque SQL could not be parsed") from exc
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            raise OpaqueCatalogError("Exactly one SELECT query is required")

        tree = statements[0]
        aliases = {}
        referenced = set()
        cte_names = {
            str(cte.alias_or_name).casefold()
            for cte in tree.find_all(exp.CTE)
            if cte.alias_or_name
        }
        for table in tree.find_all(exp.Table):
            opaque_name = str(table.name or "").casefold()
            if opaque_name in cte_names:
                continue
            real_name = self.id_to_identifier.get(opaque_name)
            if real_name is None:
                if re.fullmatch(r"o\d{5}", opaque_name):
                    raise OpaqueCatalogError("Unknown opaque table reference")
                if any(name.casefold() == opaque_name for _, name in self._objects.values()):
                    raise OpaqueCatalogError("Model returned a real table identifier")
                raise OpaqueCatalogError("SQL table reference is not an opaque identifier")
            opaque_schema = str(table.db or "").casefold()
            real_schema = (
                self.id_to_identifier.get(opaque_schema) if opaque_schema else None
            )
            if opaque_schema and real_schema is None:
                raise OpaqueCatalogError("Schema reference is not an opaque identifier")
            candidates = [
                identity for identity, (schema, name) in self._objects.items()
                if name.casefold() == real_name.casefold()
                and (
                    not real_schema
                    or schema.casefold() == real_schema.casefold()
                )
            ]
            if len(candidates) != 1:
                raise OpaqueCatalogError(
                    "Opaque table reference is missing or has an ambiguous schema"
                )
            identity = candidates[0]
            schema, table_name = self._objects[identity]
            table.set(
                "this",
                exp.to_identifier(
                    table_name,
                    quoted=not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_@$#]*", table_name)
                    or table_name.casefold() in {
                        "select", "from", "where", "group", "order", "user",
                        "table", "key", "value", "date", "time", "primary",
                        "references", "constraint", "index", "default", "identity",
                        "null", "as", "join", "on", "by", "top", "with",
                        "having", "union", "all", "distinct", "insert", "update",
                        "delete", "create", "alter", "drop", "exec", "execute",
                    },
                ),
            )
            table.set(
                "db",
                exp.to_identifier(
                    schema,
                    quoted=not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_@$#]*", schema),
                ),
            )
            alias = str(table.alias_or_name or table_name).casefold()
            aliases[alias] = identity
            aliases[opaque_name] = identity
            referenced.add(identity)

        for alias in tree.find_all(exp.Alias):
            alias_identifier = alias.args.get("alias")
            if isinstance(alias_identifier, exp.Identifier):
                opaque_alias = str(alias_identifier.name or "").casefold()
                real_alias = self.id_to_identifier.get(opaque_alias)
                if real_alias is not None:
                    alias.set(
                        "alias",
                        exp.to_identifier(
                            real_alias,
                            quoted=not re.fullmatch(
                                r"[A-Za-z_][A-Za-z0-9_@$#]*", real_alias
                            ),
                        ),
                    )

        for column in tree.find_all(exp.Column):
            opaque_column = str(column.name or "").casefold()
            if not opaque_column:
                continue
            real_column = self.id_to_identifier.get(opaque_column)
            if real_column is None:
                if re.fullmatch(r"o\d{5}", opaque_column):
                    raise OpaqueCatalogError("Unknown opaque column reference")
                if any(
                    name.casefold() == opaque_column
                    for names in self._columns_by_table.values()
                    for name in names
                ):
                    raise OpaqueCatalogError("Model returned a real column identifier")
                continue
            qualifier = str(column.table or "").casefold()
            if qualifier:
                identity = aliases.get(qualifier)
                if identity is None or real_column.casefold() not in (
                    self._columns_by_table.get(identity) or set()
                ):
                    raise OpaqueCatalogError(
                        "Opaque column does not belong to its table alias"
                    )
            else:
                matches = [
                    identity for identity in referenced
                    if real_column.casefold() in (
                        self._columns_by_table.get(identity) or set()
                    )
                ]
                if len(matches) != 1:
                    raise OpaqueCatalogError(
                        "Unqualified opaque column is ambiguous or out of scope"
                    )
            column.set(
                "this",
                exp.to_identifier(
                    real_column,
                    quoted=not re.fullmatch(
                        r"[A-Za-z_][A-Za-z0-9_@$#]*", real_column
                    ) or real_column.casefold() in {
                        "select", "from", "where", "group", "order", "user",
                        "table", "key", "value", "date", "time", "primary",
                        "references", "constraint", "index", "default", "identity",
                        "null", "as", "join", "on", "by", "top", "with",
                        "having", "union", "all", "distinct", "insert", "update",
                        "delete", "create", "alter", "drop", "exec", "execute",
                    },
                ),
            )

        return tree.sql(dialect="tsql")
