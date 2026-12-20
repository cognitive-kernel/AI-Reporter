"""Snapshot-scoped semantic retrieval using safe schema descriptors only.

No sampled cell values are embedded or persisted. Embeddings are isolated by
snapshot, embedding model, and descriptor version through KnowledgeStore cache.
"""
import hashlib
import math


INDEX_VERSION = "profile_embedding_v1"


def _safe_descriptor(table):
    parts = [
        str(table.get("schema") or ""),
        str(table.get("table") or ""),
        "table_tokens " + " ".join(str(x) for x in table.get("semantic_tokens", []) if isinstance(x, str)),
    ]
    for column in table.get("columns", []):
        if not isinstance(column, dict):
            continue
        semantics = column.get("sample_value_semantics") or {}
        matched = []
        if isinstance(semantics, dict):
            for values in (semantics.get("matched_terms") or {}).values():
                if isinstance(values, list):
                    matched.extend(x for x in values if isinstance(x, str))
        parts.append("column " + " ".join([
            str(column.get("column") or ""),
            str(column.get("data_type") or ""),
            " ".join(str(x) for x in column.get("semantic_roles", []) if isinstance(x, str)),
            " ".join(str(x) for x in column.get("semantic_tokens", []) if isinstance(x, str)),
            " ".join(matched),
        ]))
    return "\n".join(part for part in parts if part.strip())[:8192]


def _cosine(left, right):
    if not left or len(left) != len(right):
        raise ValueError("Embedding dimensions do not match")
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if not left_norm or not right_norm:
        return 0.0
    return dot / (left_norm * right_norm)


def rank_profile_tables_by_embedding(
    profile, question, ollama, model, knowledge_store, snapshot_id, limit=30,
):
    """Rank profile tables semantically; return [] when embedding is not configured."""
    if not isinstance(model, str) or not model.strip() or not str(question or "").strip():
        return []
    if not knowledge_store or snapshot_id is None:
        return []
    tables = [
        table for table in (profile or {}).get("tables", [])
        if isinstance(table, dict) and table.get("table_id")
    ]
    if not tables:
        return []
    query_vector = ollama.embed(model, str(question)[:8192])[0]
    cache_type = f"{INDEX_VERSION}:{model.strip()}"
    documents = []
    missing = []
    for table in tables:
        descriptor = _safe_descriptor(table)
        if not descriptor.strip():
            continue
        digest = hashlib.sha256(descriptor.encode("utf-8")).hexdigest()
        cached = knowledge_store.get_cached_analysis(
            snapshot_id, cache_type, {"table_id": str(table["table_id"]), "descriptor": digest}
        )
        if isinstance(cached, dict) and isinstance(cached.get("vector"), list):
            vector = cached["vector"]
        else:
            missing.append((table, descriptor, digest))
            continue
        documents.append((table, vector, digest))
    for offset in range(0, len(missing), 128):
        batch = missing[offset:offset + 128]
        vectors = ollama.embed(model, [item[1] for item in batch])
        for (table, _descriptor, digest), vector in zip(batch, vectors, strict=True):
            key = {"table_id": str(table["table_id"]), "descriptor": digest}
            knowledge_store.save_cached_analysis(
                snapshot_id, cache_type, key,
                {"vector": vector, "descriptor_version": INDEX_VERSION},
            )
            documents.append((table, vector, digest))
    ranked = []
    for table, vector, digest in documents:
        score = _cosine(query_vector, vector)
        ranked.append((score, table, digest))
    ranked.sort(key=lambda item: (item[0], str(item[1].get("table_id") or "")), reverse=True)
    results = []
    for score, table, digest in ranked[:max(1, min(int(limit), 200))]:
        results.append({
            **table,
            "retrieval_method": "snapshot_scoped_semantic_embedding",
            "retrieval_evidence": {
                "score": score,
                "embedding_model": model.strip(),
                "descriptor_version": INDEX_VERSION,
                "descriptor_sha256": digest,
                "raw_cell_values_embedded": False,
                "live_validation_required": True,
            },
        })
    return results
