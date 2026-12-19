"""Fail-closed protection against aggregate fanout across SQL Server joins.

This is a structural safety gate, not a business-semantic validator. It prevents
known parent-side measures from being summed after one-to-many joins and refuses
aggregate joins whose cardinality cannot be supported by trusted catalog FKs.
"""
from collections import defaultdict

import sqlglot
from sqlglot import exp


class UnsafeAggregateJoin(ValueError):
    """Raised when an aggregate query can multiply rows across a join."""


def _identity(schema, table):
    return (str(schema or "").casefold(), str(table or "").casefold())


def _table_identity(table):
    return _identity(table.db, table.name)


def _foreign_key_groups(foreign_keys):
    groups = defaultdict(list)
    for fk in foreign_keys:
        name = str(fk.get("foreign_key_name") or "")
        parent = _identity(fk.get("parent_schema"), fk.get("parent_table"))
        if not name or not all(parent):
            continue
        groups[(parent, name)].append(fk)
    return groups


def _join_equalities(join):
    equalities = set()
    condition = join.args.get("on")
    if condition is None:
        return equalities
    for equality in condition.find_all(exp.EQ):
        left, right = equality.this, equality.expression
        if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
            continue
        left_alias = str(left.table or "").casefold()
        right_alias = str(right.table or "").casefold()
        if not left_alias or not right_alias:
            continue
        equalities.add((
            left_alias, str(left.name).casefold(),
            right_alias, str(right.name).casefold(),
        ))
        equalities.add((
            right_alias, str(right.name).casefold(),
            left_alias, str(left.name).casefold(),
        ))
    return equalities


def _fk_matches_join(rows, equalities, alias_to_identity, target_alias):
    first = rows[0]
    parent = _identity(first.get("parent_schema"), first.get("parent_table"))
    referenced = _identity(
        first.get("referenced_schema"), first.get("referenced_table")
    )
    for row in rows:
        parent_column = str(row.get("parent_column") or "").casefold()
        referenced_column = str(row.get("referenced_column") or "").casefold()
        matched = False
        for left_alias, left_column, right_alias, right_column in equalities:
            if target_alias not in {left_alias, right_alias}:
                continue
            left_identity = alias_to_identity.get(left_alias)
            right_identity = alias_to_identity.get(right_alias)
            if (
                left_identity == parent and left_column == parent_column
                and right_identity == referenced
                and right_column == referenced_column
            ) or (
                left_identity == referenced and left_column == referenced_column
                and right_identity == parent
                and right_column == parent_column
            ):
                matched = True
                break
        if not matched:
            return False
    return True


def validate_aggregate_join_safety(sql, snapshot):
    """Reject aggregate joins whose cardinality or measure grain is not proven.

    Every join in an aggregate SELECT must match all columns of a trusted,
    enabled FK. Aggregating a referenced (one-side) table's measure across its
    referencing (many-side) table is rejected to prevent fanout.
    """
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item]
    except (sqlglot.errors.ParseError, ValueError) as exc:
        raise UnsafeAggregateJoin("aggregate_join_sql_parse_failed") from exc

    catalog = (snapshot or {}).get("catalog", {})
    fk_groups = _foreign_key_groups(catalog.get("foreign_keys", []))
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

            alias_to_identity = {
                alias: _table_identity(table) for alias, table in tables.items()
            }
            query_identities = set(alias_to_identity.values())
            matched_fks = []
            for join in joins:
                target = join.this
                if not isinstance(target, exp.Table):
                    raise UnsafeAggregateJoin("aggregate_join_target_unresolved")
                target_identity = _table_identity(target)
                if target_identity not in query_identities:
                    raise UnsafeAggregateJoin("aggregate_join_target_outside_scope")
                target_alias = target.alias_or_name.casefold()
                equalities = _join_equalities(join)
                candidates = [
                    rows for rows in fk_groups.values()
                    if _fk_matches_join(
                        rows, equalities, alias_to_identity, target_alias
                    )
                ]
                if not candidates:
                    raise UnsafeAggregateJoin("aggregate_join_cardinality_unverified")
                trusted = [
                    rows for rows in candidates
                    if not any(row.get("is_disabled") or row.get("is_not_trusted")
                               for row in rows)
                ]
                if not trusted:
                    raise UnsafeAggregateJoin("aggregate_join_foreign_key_untrusted")
                matched_fks.extend(trusted)

            for projection in aggregates:
                aggregate_columns = list(projection.find_all(exp.Column))
                if not aggregate_columns:
                    raise UnsafeAggregateJoin(
                        "aggregate_measure_grain_ambiguous"
                    )
                for column in aggregate_columns:
                    alias = str(column.table or "").casefold()
                    measure_table = alias_to_identity.get(alias)
                    if measure_table is None:
                        if not alias:
                            raise UnsafeAggregateJoin(
                                "aggregate_measure_table_ambiguous"
                            )
                        continue
                    if any(
                        measure_table == _identity(
                            rows[0].get("referenced_schema"),
                            rows[0].get("referenced_table"),
                        )
                        for rows in matched_fks
                    ):
                        raise UnsafeAggregateJoin(
                            "parent_side_measure_may_be_multiplied_by_detail_join"
                        )

    return {
        "safe": True,
        "method": "trusted_foreign_key_aggregate_fanout_guard_v2",
        "scope": "aggregate_selects_with_joins",
    }
