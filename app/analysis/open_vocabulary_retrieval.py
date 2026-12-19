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
    """Rank every profiled table by query-term evidence, without arbitrary top-N gating."""
    query_terms = normalize_terms(terms)
    if not query_terms:
        return []
    ranked = []
    for table in (profile or {}).get("tables", []):
        if not isinstance(table, dict) or not table.get("table_id"):
            continue
        fields = []
        fields.extend([table.get("schema"), table.get("table")])
        fields.extend(table.get("semantic_tokens") or [])
        matched = []
        column_evidence = []
        for column in table.get("columns", []):
            if not isinstance(column, dict):
                continue
            column_fields = [
                column.get("column"), *(column.get("semantic_tokens") or [])
            ]
            semantics = column.get("sample_value_semantics") or {}
            for values in (semantics.get("matched_terms") or {}).values():
                column_fields.extend(values if isinstance(values, list) else [])
            normalized_fields = normalize_terms([
                str(value) for value in column_fields if value is not None
            ])
            hits = [term for term in query_terms if any(
                term == field or term in field.split() or field in term.split()
                for field in normalized_fields
            )]
            if hits:
                matched.extend(hits)
                column_evidence.append({
                    "column": column.get("column"),
                    "matched_terms": sorted(set(hits)),
                    "evidence": "column_name_or_allowlisted_sample_semantics",
                })
        normalized_table_fields = normalize_terms([
            str(value) for value in fields if value is not None
        ])
        table_hits = [term for term in query_terms if any(
            term == field or term in field.split() or field in term.split()
            for field in normalized_table_fields
        )]
        matched.extend(table_hits)
        matched = sorted(set(matched))
        if not matched:
            continue
        score = len(matched) * 5 + len(column_evidence) * 2 + len(table_hits) * 3
        ranked.append((score, {
            **table,
            "retrieval_method": "open_vocabulary_profile_term_match",
            "retrieval_evidence": {
                "matched_query_terms": matched,
                "matched_table_terms": sorted(set(table_hits)),
                "matched_columns": column_evidence[:20],
                "score": score,
                "model_output_used_as_vocabulary_only": True,
                "live_validation_required": True,
            },
        }))
    ranked.sort(key=lambda item: (
        item[0], int(item[1].get("relationship_count") or 0),
        str(item[1].get("table_id") or ""),
    ), reverse=True)
    return [item for _, item in ranked[:max(1, int(limit))]]
