from collections import defaultdict, deque


def build_relationship_evidence(snapshot, id_by_identity, candidate_ids,
                                max_hops=4, max_paths=200, max_explored=50000,
                                data_relationships=None, module_analysis=None):
    """Build bounded paths from declared and data-discovered relationships.

    Declared foreign keys remain distinguishable from inferred links. Inferred
    edges retain their validation state and are never promoted to declared FKs.
    """
    catalog = (snapshot or {}).get("catalog", {})
    adjacency = defaultdict(list)
    direct = []
    seen_edges = set()

    def add_edge(edge, confidence_key):
        source_id = str(edge.get("from_table_id") or "")
        target_id = str(edge.get("to_table_id") or "")
        if not source_id or not target_id or source_id == target_id:
            return
        identity = (source_id, target_id, edge.get("direction"),
                    repr(edge.get(confidence_key)), repr(edge.get("from_table")),
                    repr(edge.get("to_table")))
        if identity in seen_edges:
            return
        seen_edges.add(identity)
        direct_edge = edge
        if edge.get("evidence_type") == "declared_fk":
            direct_edge = {
                "from_table_id": source_id,
                "to_table_id": target_id,
                "direction": "declared_fk",
                "foreign_key": edge.get("foreign_key", {}),
            }
        direct.append(direct_edge)
        adjacency[source_id].append({
            "table_id": target_id, "edge": edge, "traversal": "forward",
        })
        adjacency[target_id].append({
            "table_id": source_id, "edge": edge, "traversal": "reverse",
        })

    for fk in catalog.get("foreign_keys", []):
        parent = (
            str(fk.get("parent_schema") or "").casefold(),
            str(fk.get("parent_table") or "").casefold(),
        )
        referenced = (
            str(fk.get("referenced_schema") or "").casefold(),
            str(fk.get("referenced_table") or "").casefold(),
        )
        source_id = id_by_identity.get(parent)
        target_id = id_by_identity.get(referenced)
        if not source_id or not target_id:
            continue
        metadata = {
            key: value for key, value in fk.items()
            if key not in {
                "parent_schema", "parent_table",
                "referenced_schema", "referenced_table",
            }
        }
        add_edge({
            "from_table_id": str(source_id),
            "to_table_id": str(target_id),
            "direction": "declared_fk",
            "evidence_type": "declared_fk",
            "verified": True,
            "foreign_key": metadata,
        }, "foreign_key")

    # Static SQL JOINs are useful relationship hypotheses, but never
    # equivalent to declared foreign keys or live-validated data joins.
    for module in (module_analysis or {}).get("modules", []):
        if not isinstance(module, dict) or module.get("parse_status") != "parsed":
            continue
        for join in module.get("join_evidence", []):
            if not isinstance(join, dict):
                continue
            for pair in join.get("equality_pairs", []):
                if not isinstance(pair, dict):
                    continue
                left, right = pair.get("left") or {}, pair.get("right") or {}
                # Explicit database qualifiers are excluded until they can be
                # resolved against a source-specific catalog identity.
                if left.get("source_database") or right.get("source_database"):
                    continue
                left_identity = (
                    str(left.get("source_schema") or "").casefold(),
                    str(left.get("source_name") or "").casefold(),
                )
                right_identity = (
                    str(right.get("source_schema") or "").casefold(),
                    str(right.get("source_name") or "").casefold(),
                )
                source_id = id_by_identity.get(left_identity)
                target_id = id_by_identity.get(right_identity)
                if not source_id or not target_id or source_id == target_id:
                    continue
                add_edge({
                    "from_table_id": str(source_id),
                    "to_table_id": str(target_id),
                    "direction": "static_sql_join",
                    "evidence_type": "static_sql_join",
                    "verified": False,
                    "confidence": "structural",
                    "validation_status": "static_sql_join_not_live_validated",
                    "from_table": {
                        "schema": left.get("source_schema"),
                        "table": left.get("source_name"),
                        "column": left.get("column"),
                    },
                    "to_table": {
                        "schema": right.get("source_schema"),
                        "table": right.get("source_name"),
                        "column": right.get("column"),
                    },
                    "module": {"schema": module.get("schema"), "name": module.get("name")},
                    "join_type": join.get("join_type"),
                    "select_id": join.get("select_id"),
                }, "evidence_type")

    for link in (data_relationships or {}).get("relationships", []):
        if not isinstance(link, dict):
            continue
        status = link.get("validation_status")
        full_scope_validated = (
            status == "validated_full_scope_read_only_join"
            and link.get("validation_scope") == "full_table"
        )
        evidence_type = (
            "validated_full_scope_read_only_join" if full_scope_validated
            else "probable_sample_value_overlap"
        )
        add_edge({
            "from_table_id": str(link.get("from_table_id") or ""),
            "to_table_id": str(link.get("to_table_id") or ""),
            "direction": evidence_type,
            "evidence_type": evidence_type,
            "verified": full_scope_validated,
            "confidence": link.get("confidence", "low"),
            "validation_status": status or "not_validated",
            "from_table": link.get("from_table"),
            "to_table": link.get("to_table"),
            "shared_distinct_value_count": link.get("shared_distinct_value_count"),
            "smaller_sample_coverage": link.get("smaller_sample_coverage"),
            "larger_sample_coverage": link.get("larger_sample_coverage"),
        }, "evidence_type")

    targets = {str(value) for value in candidate_ids}
    paths, emitted = [], set()
    explored, truncated = 0, False
    for start in sorted(targets):
        queue = deque([(start, [start], [])])
        while queue and len(paths) < max_paths and explored < max_explored:
            current, nodes, steps = queue.popleft()
            explored += 1
            if len(steps) >= max_hops:
                continue
            neighbors = sorted(
                adjacency.get(current, []),
                key=lambda item: (
                    item["table_id"], item["traversal"],
                    item["edge"].get("evidence_type", ""),
                ),
            )
            for neighbor in neighbors:
                next_id = neighbor["table_id"]
                if next_id in nodes:
                    continue
                edge = neighbor["edge"]
                next_nodes = nodes + [next_id]
                next_steps = steps + [{
                    "from_table_id": current,
                    "to_table_id": next_id,
                    "traversal": neighbor["traversal"],
                    "evidence_type": edge.get("evidence_type"),
                    "verified": edge.get("verified", False),
                    "confidence": edge.get("confidence"),
                    "validation_status": edge.get("validation_status"),
                    "foreign_key": edge.get("foreign_key"),
                    "declared_from_table_id": edge.get("from_table_id")
                        if edge.get("evidence_type") == "declared_fk" else None,
                    "declared_to_table_id": edge.get("to_table_id")
                        if edge.get("evidence_type") == "declared_fk" else None,
                    "from_column": edge.get("from_table"),
                    "to_column": edge.get("to_table"),
                }]
                if next_id in targets and len(next_steps) >= 2:
                    key = tuple(next_nodes)
                    canonical = min(key, tuple(reversed(key)))
                    if canonical not in emitted:
                        emitted.add(canonical)
                        types = sorted({step["evidence_type"] for step in next_steps
                                        if step.get("evidence_type")})
                        paths.append({
                            "table_ids": next_nodes,
                            "hop_count": len(next_steps),
                            "evidence_type": (
                                "mixed_relationship_path" if len(types) > 1
                                else "foreign_key_path" if types == ["declared_fk"]
                                else (types[0] if types else "unknown")
                            ),
                            "evidence_types": types,
                            "all_edges_verified": all(
                                step.get("verified") is True for step in next_steps
                            ),
                            "steps": next_steps,
                        })
                    continue
                queue.append((next_id, next_nodes, next_steps))
            if len(paths) >= max_paths or explored >= max_explored:
                truncated = True
                break
        if len(paths) >= max_paths or explored >= max_explored:
            truncated = True
            break

    return {
        "direct_relationships": direct,
        "indirect_paths": paths,
        "max_hops": max_hops,
        "truncated": truncated or len(paths) >= max_paths,
        "explored_states": explored,
    }
