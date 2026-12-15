from collections import defaultdict, deque


def build_relationship_evidence(snapshot, id_by_identity, candidate_ids,
                                max_hops=4, max_paths=200, max_explored=50000):
    """Build deterministic FK paths between candidate tables.

    Edges are traversable in both directions, while preserving the declared
    FK direction and column metadata. Only catalog-declared foreign keys are
    treated as proven relationships.
    """
    catalog = snapshot.get("catalog", {})
    adjacency = defaultdict(list)
    direct = []
    seen_edges = set()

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
        edge = {
            "from_table_id": source_id,
            "to_table_id": target_id,
            "direction": "declared_fk",
            "foreign_key": metadata,
        }
        edge_key = (source_id, target_id, repr(sorted(metadata.items())))
        if edge_key not in seen_edges:
            seen_edges.add(edge_key)
            direct.append(edge)

        adjacency[source_id].append({
            "table_id": target_id, "edge": edge, "traversal": "forward",
        })
        adjacency[target_id].append({
            "table_id": source_id, "edge": edge, "traversal": "reverse",
        })

    targets = set(candidate_ids)
    paths = []
    emitted = set()
    explored = 0
    truncated = False
    for start in sorted(targets):
        queue = deque([(start, [start], [])])
        while queue and len(paths) < max_paths and explored < max_explored:
            current, nodes, steps = queue.popleft()
            explored += 1
            if len(steps) >= max_hops:
                continue
            for neighbor in sorted(
                adjacency.get(current, []),
                key=lambda item: (item["table_id"], item["traversal"],
                                  repr(item["edge"]["foreign_key"])),
            ):
                next_id = neighbor["table_id"]
                if next_id in nodes:
                    continue
                next_nodes = nodes + [next_id]
                next_steps = steps + [{
                    "from_table_id": current,
                    "to_table_id": next_id,
                    "traversal": neighbor["traversal"],
                    "foreign_key": neighbor["edge"]["foreign_key"],
                    "declared_from_table_id": neighbor["edge"]["from_table_id"],
                    "declared_to_table_id": neighbor["edge"]["to_table_id"],
                }]
                if next_id in targets and len(next_steps) >= 2:
                    key = tuple(next_nodes)
                    reverse_key = tuple(reversed(next_nodes))
                    canonical = min(key, reverse_key)
                    if canonical not in emitted:
                        emitted.add(canonical)
                        paths.append({
                            "table_ids": next_nodes,
                            "hop_count": len(next_steps),
                            "evidence_type": "foreign_key_path",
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
