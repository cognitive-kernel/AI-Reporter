"""Deterministic ranking metrics for schema and evidence retrieval evaluation."""


def recall_at_k(expected_items, retrieved_items, k: int = 5) -> float:
    if int(k) < 1:
        raise ValueError("k must be a positive integer")
    expected = {str(item) for item in expected_items if item is not None}
    if not expected:
        return 1.0
    retrieved = [str(item) for item in (retrieved_items or [])[:max(1, int(k))]]
    return len(expected.intersection(retrieved)) / len(expected)


def reciprocal_rank(expected_items, retrieved_items) -> float:
    expected = {str(item) for item in expected_items if item is not None}
    if not expected:
        return 1.0
    for index, item in enumerate(retrieved_items or [], start=1):
        if str(item) in expected:
            return 1.0 / index
    return 0.0


def mean_reciprocal_rank(rows) -> float:
    values = [reciprocal_rank(row.get("expected", []), row.get("retrieved", [])) for row in rows]
    return sum(values) / len(values) if values else 0.0
