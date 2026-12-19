"""Fail-closed protection against aggregate fanout across SQL Server joins.

This is a structural safety gate, not a business-semantic validator. It prevents
known parent-side measures from being summed after one-to-many joins and refuses
aggregate joins whose cardinality cannot be supported by trusted catalog FKs.
"""
import sqlglot
from sqlglot import exp


class UnsafeAggregateJoin(ValueError):
    """Raised when an aggregate query can multiply rows across a join."""


def _identity(schema, table):
    return (str(schema or "").casefold(), str(table or "").casefold())


def _table_identity(table):
    return _identity(table.db, table.name)


def validate_aggregate_join_safety(sql, snapshot):
    """Reject aggregate joins whose cardinality or measure grain is not proven.

    Trusted, enabled SQL Server foreign keys are used only as relationship
    evidence. Sampled relationship cardinality is intentionally not promoted
    to a database-wide guarantee.
    """
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item]
    except (sqlglot.errors.ParseError, ValueError) as exc:
        raise UnsafeAggregateJoin("aggregate_join_sql_parse_failed") from exc

    catalog = (snapshot or {}).get("catalog", {})
    foreign_keys = catalog.get("foreign_keys", [])
    for statement in statements:
        for select in statement.find_all(exp.Select):
            joins = select.args.get("joins") or []
            if not joins:
                continue
            aggregates = [
                node for node in select.expressions
                if isinstance(node, exp.Expression)
                and any(True for _ in node.find_all(exp.AggFunc))
            ]
            if not aggregates:
                continue

            tables = {
                table.alias_or_name.casefold(): table
                for table in select.find_all(exp.Table)
                if table.name
            }
            if len(tables) < 2:
                raise UnsafeAggregateJoin("aggregate_join_table_scope_unresolved")

            query_identities = {_table_identity(table) for table in tables.values()}
            relevant_fks = []
            for fk in foreign_keys:
                parent = _identity(fk.get("parent_schema"), fk.get("parent_table"))
                referenced = _identity(
                    fk.get("referenced_schema"), fk.get("referenced_table")
                )
                if parent in query_identities and referenced in query_identities:
                    relevant_fks.append((fk, parent, referenced))

            # A join without a matching, trusted FK has unknown cardinality.
            if not relevant_fks:
                raise UnsafeAggregateJoin("aggregate_join_cardinality_unverified")
            if any(
                fk.get("is_disabled") or fk.get("is_not_trusted")
                for fk, _, _ in relevant_fks
            ):
                raise UnsafeAggregateJoin("aggregate_join_foreign_key_untrusted")

            alias_to_identity = {
                alias: _table_identity(table) for alias, table in tables.items()
            }
            for projection in aggregates:
                for column in projection.find_all(exp.Column):
                    alias = str(column.table or "").casefold()
                    measure_table = alias_to_identity.get(alias)
                    if measure_table is None:
                        # Unqualified aggregate columns cannot be assigned a
                        # reliable grain in a multi-table query.
                        if not alias:
                            raise UnsafeAggregateJoin(
                                "aggregate_measure_table_ambiguous"
                            )
                        continue
                    if any(
                        measure_table == referenced
                        and any(
                            identity == parent
                            for identity in query_identities
                        )
                        for _, parent, referenced in relevant_fks
                    ):
                        raise UnsafeAggregateJoin(
                            "parent_side_measure_may_be_multiplied_by_detail_join"
                        )

    return {
        "safe": True,
        "method": "trusted_foreign_key_aggregate_fanout_guard_v1",
        "scope": "aggregate_selects_with_joins",
    }
