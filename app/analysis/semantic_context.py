"""Bounded graph-aware context assembly for semantic inference.

Primary inference chunks stay small, while every chunk receives compact summaries
of directly related tables and typed relationship evidence. Raw rows and values
are never copied into this context.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict, deque


def _table_weight(table):
    columns = table.get("columns") or []
    return 1 + min(len(columns), 80) // 4 + min(int(table.get("approximate_row_count") or 0), 1_000_000) // 100_000


def _safe_type_family(value):
    kind = str(value or "").casefold()
    if kind in {"tinyint", "smallint", "int", "bigint"}:
        return "integer"
    if kind in {"decimal", "numeric", "money", "smallmoney", "float", "real"}:
        return "numeric"
    if kind in {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time"}:
        return "date"
    if kind in {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}:
        return "text"
    if kind == "uniqueidentifier":
        return "guid"
    if kind == "bit":
        return "boolean"
    return "other"


def _table_summary(table):
    columns = []
    for index, column in enumerate(table.get("columns") or [], start=1):
        if not isinstance(column, dict):
            continue
        columns.append({
            "column_ref": f"{table.get('table_id')}:C{index:04d}",
            "type_family": _safe_type_family(column.get("data_type")),
            "nonnull_ratio": _ratio(column.get("sample_null_ratio")),
            "distinct_ratio": _ratio(column.get("sample_distinct_ratio")),
            "value_kinds": sorted(
                str(key)[:24] for key in (column.get("sample_value_kinds") or {})
            )[:8],
        })
    return {
        "table_id": str(table.get("table_id") or ""),
        "column_count": int(table.get("column_count") or len(columns)),
        "sampled_rows": int(table.get("sampled_rows") or 0),
        "approximate_row_count": int(table.get("approximate_row_count") or 0),
        "columns": columns[:80],
    }


def _ratio(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 4) if 0 <= number <= 1 else None


def _edge_strength(edge):
    if edge.get("verified") is True or edge.get("evidence_type") == "declared_fk":
        return 1.0
    confidence = str(edge.get("confidence") or "").casefold()
    if confidence in {"high", "strong"}:
        return 0.8
    if confidence in {"medium", "structural"}:
        return 0.55
    return 0.3


def build_contextual_inference_batches(
    tables, relationships, max_tables=6, max_context_tables=24,
):
    """Return stable chunks plus bounded one-hop context from the full graph.

    A chunk is not treated as an isolated semantic world: all direct edges crossing
    its boundary are retained, and related table profiles are supplied compactly.
    Disconnected catalogs keep the legacy stable batching behavior.
    """
    tables_by_id = {
        str(item.get("table_id")): item for item in tables
        if isinstance(item, dict) and item.get("table_id")
    }
    edges = [
        edge for edge in (relationships or [])
        if isinstance(edge, dict)
        and str(edge.get("from_table_id") or "") in tables_by_id
        and str(edge.get("to_table_id") or "") in tables_by_id
        and edge.get("from_table_id") != edge.get("to_table_id")
    ]
    if not edges:
        numeric_groups = defaultdict(list)
        fallback = []
        for table in tables:
            table_id = str(table.get("table_id") or "")
            if table_id.startswith("T") and table_id[1:].isdigit() and int(table_id[1:]) > 0:
                number = int(table_id[1:])
                numeric_groups[(number - 1) // 6].append((number, table_id, table))
            else:
                fallback.append((table_id, table))
        legacy = []
        for bucket, entries in sorted(numeric_groups.items()):
            entries.sort(key=lambda item: (item[0], item[1]))
            legacy.append((f"batch-{bucket:06d}", [item[2] for item in entries]))
        for table_id, table in sorted(fallback, key=lambda item: item[0]):
            digest = hashlib.sha256(table_id.encode("utf-8")).hexdigest()
            legacy.append((f"table-{digest}", [table]))
        return [(key, batch, {"related_tables": [], "relationships": []})
                for key, batch in sorted(legacy, key=lambda item: item[0])]

    adjacency = defaultdict(set)
    for edge in edges:
        left, right = str(edge["from_table_id"]), str(edge["to_table_id"])
        adjacency[left].add(right)
        adjacency[right].add(left)

    components = []
    unseen = set(tables_by_id)
    while unseen:
        root = min(unseen)
        queue = deque([root])
        component = []
        unseen.remove(root)
        while queue:
            current = queue.popleft()
            component.append(current)
            for neighbor in sorted(adjacency[current]):
                if neighbor in unseen:
                    unseen.remove(neighbor)
                    queue.append(neighbor)
        components.append(sorted(component))

    limit = max(1, int(max_tables))
    context_limit = max(1, int(max_context_tables))
    work_units = []
    for component in components:
        component_id = hashlib.sha256(
            "|".join(component).encode("utf-8")
        ).hexdigest()[:12]
        # Deterministic greedy chunks use table evidence size, not only table count.
        ordered = sorted(
            component,
            key=lambda key: (-_table_weight(tables_by_id[key]), key),
        )
        chunks, current, weight = [], [], 0
        for table_id in ordered:
            next_weight = _table_weight(tables_by_id[table_id])
            if current and (len(current) >= limit or weight + next_weight > 48):
                chunks.append(current)
                current, weight = [], 0
            current.append(table_id)
            weight += next_weight
        if current:
            chunks.append(current)

        for index, chunk_ids in enumerate(chunks, start=1):
            primary = [tables_by_id[key] for key in sorted(chunk_ids)]
            primary_set = set(chunk_ids)
            related_ids = set()
            relevant_edges = []
            for edge in edges:
                left, right = str(edge["from_table_id"]), str(edge["to_table_id"])
                if left in primary_set or right in primary_set:
                    relevant_edges.append({
                        "from_table_id": left,
                        "to_table_id": right,
                        "evidence_type": str(edge.get("evidence_type") or "unknown")[:48],
                        "verified": edge.get("verified") is True,
                        "confidence": edge.get("confidence"),
                        "validation_status": edge.get("validation_status"),
                        "shared_distinct_value_count": edge.get("shared_distinct_value_count"),
                        "smaller_sample_coverage": edge.get("smaller_sample_coverage"),
                        "larger_sample_coverage": edge.get("larger_sample_coverage"),
                    })
                    if left not in primary_set:
                        related_ids.add(left)
                    if right not in primary_set:
                        related_ids.add(right)
            related = sorted(related_ids, key=lambda key: (-_table_weight(tables_by_id[key]), key))
            summaries = [_table_summary(tables_by_id[key]) for key in related[:context_limit]]
            context = {
                "component_id": component_id,
                "component_table_count": len(component),
                "chunk_index": index,
                "chunk_count": len(chunks),
                "related_tables": summaries,
                "omitted_related_table_count": max(0, len(related) - len(summaries)),
                "relationships": relevant_edges[:300],
                "omitted_relationship_count": max(0, len(relevant_edges) - 300),
                "relationship_evidence_is_not_business_truth": True,
            }
            chunk_hash = hashlib.sha256(
                "|".join(sorted(chunk_ids)).encode("utf-8")
            ).hexdigest()[:12]
            key = f"graph-{component_id}-{chunk_hash}"
            work_units.append((key, primary, context))
    return sorted(work_units, key=lambda item: item[0])
