"""Build only database-specific glossary entries explicitly supported by evidence.

No fixed concept-to-translation dictionary is maintained. Terms must be supplied
by the open-vocabulary analysis for a specific database and remain hypotheses.
"""


def build_business_glossary(concept_evidence):
    """Expose explicitly supplied terms without inventing vocabulary mappings."""
    concepts = (concept_evidence or {}).get("concepts", {})
    entries = []
    for concept, candidates in sorted(concepts.items()):
        objects = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            terms = candidate.get("terms")
            if not isinstance(terms, dict) or not (
                terms.get("fa") or terms.get("en")
            ):
                continue
            objects.append({
                "schema": candidate.get("schema"),
                "table": candidate.get("table"),
                "table_id": candidate.get("table_id"),
                "confidence": candidate.get("confidence", "low"),
                "evidence": candidate.get("evidence", []),
                "validated": False,
            })
        if objects:
            entries.append({
                "concept": concept,
                "terms": {
                    "fa": list(dict.fromkeys(str(x) for x in
                        (next((c.get("terms", {}).get("fa", []) for c in candidates
                               if isinstance(c, dict) and c.get("terms")), [])))),
                    "en": list(dict.fromkeys(str(x) for x in
                        (next((c.get("terms", {}).get("en", []) for c in candidates
                               if isinstance(c, dict) and c.get("terms")), [])))),
                },
                "objects": objects,
                "validated": False,
                "status": "hypothesis",
            })
    return {
        "version": "2.0",
        "entries": entries,
        "entry_count": len(entries),
        "object_count": sum(len(item["objects"]) for item in entries),
        "limitations": [
            "No fixed business vocabulary or translation mapping is used.",
            "Terms and object mappings remain hypotheses until independently validated.",
        ],
    }
