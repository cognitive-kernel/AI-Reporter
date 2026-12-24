"""Open-vocabulary retrieval over the complete database profile.

The language model proposes search vocabulary only. Candidate identity and ranking
are computed locally from the stored catalog/profile; live SQL validation remains
a separate required step.
"""
import json
import re


MAX_QUERY_TERMS = 32


def normalize_terms(values):
    terms = []
    seen = set()
    for value in values or []:
        if not isinstance(value, str):
            continue
        value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", value)
        normalized = value.replace("ي", "ی").replace("ك", "ک").casefold().strip()
        normalized = re.sub(r"[^\w]+", " ", normalized, flags=re.UNICODE).strip()
        for token in normalized.split():
            if len(token) < 2 or token in seen:
                continue
            seen.add(token)
            terms.append(token)
            if len(terms) >= MAX_QUERY_TERMS:
                break
        if len(terms) >= MAX_QUERY_TERMS:
            break
    return terms


def expand_question_terms(ollama, model, question):
    """Ask the model for cross-language synonyms; never accept table identities from it."""
    response = ollama.chat(
        model,
        [
            {
                "role": "system",
                "content": (
                    "Extract the user's subject terms and useful cross-language synonyms "
                    "for searching a SQL Server catalog and profiled data. Include Persian "
                    "and English variants where appropriate. Do not invent database object "
                    "names. Return JSON only with a terms key containing a list of strings."
                ),
            },
            {"role": "user", "content": str(question or "")[:4000]},
        ],
        response_format="json",
        max_output_tokens=384,
    )
    if isinstance(response, dict):
        payload = response
    else:
        payload = json.loads(str(response))
    return normalize_terms(payload.get("terms", []))


def rank_profile_tables_by_terms(profile, terms, limit=30):
    """Rank only from explicit value-derived evidence; never inspect object names."""
    query_terms = set(normalize_terms(terms))
    if not query_terms:
        return []
    ranked = []
    for table in ((profile or {}).get("tables", []) + (profile or {}).get("view_profiles", [])):
        if not isinstance(table, dict) or not table.get("table_id"):
            continue
        column_evidence = []
        matched = set()
        for column in table.get("columns", []):
            if not isinstance(column, dict):
                continue
            semantics = column.get("sample_value_semantics") or {}
            observed = set(normalize_terms(semantics.get("observed_tokens") or []))
            for values in (semantics.get("matched_terms") or {}).values():
                observed.update(normalize_terms(values if isinstance(values, list) else []))
            hits = sorted(query_terms & observed)
            if hits:
                matched.update(hits)
                column_evidence.append({
                    "column": column.get("column"),
                    "matched_terms": hits,
                    "evidence": "profiled_cell_value_terms",
                })
        if not matched:
            continue
        score = len(matched) * 5 + len(column_evidence) * 2
        ranked.append((score, {
            **table,
            "retrieval_method": "open_vocabulary_profiled_value_match",
            "retrieval_evidence": {
                "matched_query_terms": sorted(matched),
                "matched_columns": column_evidence[:20],
                "score": score,
                "model_output_used_as_vocabulary_only": True,
                "object_names_used_as_evidence": False,
                "live_validation_required": True,
            },
        }))
    ranked.sort(key=lambda item: (
        item[0], int(item[1].get("relationship_count") or 0),
        str(item[1].get("table_id") or ""),
    ), reverse=True)
    return [item for _, item in ranked[:max(1, int(limit))]]
