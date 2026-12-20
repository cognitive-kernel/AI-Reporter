"""Compact, snapshot-scoped semantic question dictionary.

Entries retain query intent and catalog-validated object references only. Query
results, parameter values, credentials and sampled cell values are never stored.
"""
import hashlib
import re
import unicodedata

import sqlglot
from sqlglot import exp


DICTIONARY_VERSION = "question_dictionary_v1"
INDEX_KEY = "recent"


def normalize_question(question):
    """Canonicalize orthographic variants without discarding meaningful values."""
    value = unicodedata.normalize("NFKC", str(question or "")).casefold()
    value = value.replace("ي", "ی").replace("ك", "ک").replace("ـ", "")
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    digits = str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
        "01234567890123456789",
    )
    value = value.translate(digits).replace("\u200c", " ")
    value = re.sub(r"[؟?!]+(?=\s|$)", "", value)
    value = re.sub(r"[\s.,،؛:]+$", "", value)
    return re.sub(r"\s+", " ", value).strip()


def question_fingerprint(question):
    """Stable hash for equivalent orthography; raw questions are never retained."""
    normalized = normalize_question(question)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _bounded_strings(values, limit=20, width=160):
    if not isinstance(values, (list, tuple)):
        return []
    result = []
    for value in values:
        item = str(value or "").strip()
        if item and item not in result:
            result.append(item[:width])
        if len(result) >= limit:
            break
    return result



def _semantic_descriptors(intent_data):
    """Retain bounded semantic descriptors without upgrading model claims to facts."""
    result = {}
    for field in ("unit", "currency", "scale", "time_grain", "measure_grain"):
        raw = intent_data.get(field)
        value = str(raw.get("value") or "").strip()[:80] if isinstance(raw, dict) else ""
        result[field] = {"value": value, "validated": False}
    return result


def build_question_dictionary(question, sql, semantic_dictionary=None, snapshot_id=None):
    """Build a reusable entry from a validated SELECT and optional model intent."""
    tree = sqlglot.parse_one(sql, read="tsql")
    alias_to_table = {}
    table_names = set()
    for table in tree.find_all(exp.Table):
        if not table.name:
            continue
        qualified = ".".join(part for part in (table.db, table.name) if part)
        table_names.add(qualified)
        alias_to_table[str(table.alias_or_name).casefold()] = qualified
        alias_to_table[str(table.name).casefold()] = qualified
    tables = sorted(table_names)
    columns = set()
    for column in tree.find_all(exp.Column):
        if not column.name or column.name == "*":
            continue
        qualifier = str(column.table or "").casefold()
        resolved_table = alias_to_table.get(qualifier, column.table)
        reference = ".".join(
            part for part in (resolved_table, column.name) if part
        )
        columns.add(reference)
    columns = sorted(columns)
    aggregates = sorted({
        node.sql_name().upper()
        for node in tree.walk()
        if isinstance(node, exp.AggFunc)
    })
    joins = sum(1 for _ in tree.find_all(exp.Join))
    grouped = tree.args.get("group") is not None
    ordered = tree.args.get("order") is not None
    intent_data = semantic_dictionary if isinstance(semantic_dictionary, dict) else {}
    fingerprint = question_fingerprint(question)
    intent = str(intent_data.get("intent") or "").strip()[:500]
    concepts = _bounded_strings(intent_data.get("concepts"), 12)
    semantic_shape = {
        "operation": str(intent_data.get("operation") or "").strip()[:80],
        "measures": _bounded_strings(intent_data.get("measures"), 12),
        "dimensions": _bounded_strings(intent_data.get("dimensions"), 12),
        "formula_components": _bounded_strings(
            intent_data.get("formula_components"), 16
        ),
        "evidence_requirements": _bounded_strings(
            intent_data.get("evidence_requirements"), 12
        ),
        "ambiguities": _bounded_strings(intent_data.get("ambiguities"), 8),
        **_semantic_descriptors(intent_data),
    }
    return {
        "version": DICTIONARY_VERSION,
        "snapshot_id": snapshot_id,
        "question_fingerprint": fingerprint,
        "intent": intent,
        "concepts": concepts,
        **semantic_shape,
        "tables": tables[:40],
        "columns": columns[:100],
        "operations": {
            "aggregates": aggregates,
            "grouped": grouped,
            "ordered": ordered,
            "join_count": joins,
        },
        "evidence_status": "query_references_validated_against_snapshot",
        "reusable_as_fact": False,
    }


def relevant_dictionary_entries(entries, candidate_tables, limit=12):
    """Return prior mappings that overlap current schema-grounded candidates."""
    candidates = {str(value).casefold() for value in candidate_tables or []}
    ranked = []
    for position, item in enumerate(entries if isinstance(entries, list) else []):
        if not isinstance(item, dict) or item.get("version") != DICTIONARY_VERSION:
            continue
        if item.get("reusable_as_fact") is True:
            continue
        tables = {str(value).casefold() for value in item.get("tables", [])}
        overlap = len(candidates & tables)
        # Keep recent zero-overlap entries too: the model performs semantic
        # intent matching; the caller can rehydrate their exact table refs.
        ranked.append((overlap, -position, item))
    ranked.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    return [item for _, _, item in ranked[:max(1, int(limit))]]

def build_discovery_dictionary(question, analysis, profile, snapshot_id=None):
    """Persist validated discovery mappings without retaining the full question."""
    analysis = analysis if isinstance(analysis, dict) else {}
    profile = profile if isinstance(profile, dict) else {}
    identities = profile.get("table_identity_map", {})
    validated_ids = {
        str(item.get("table_id"))
        for item in analysis.get("tables", [])
        if isinstance(item, dict) and (
            item.get("validation") == "live_row_count_checked"
        )
    }
    tables = sorted({
        ".".join(part for part in (
            identities.get(table_id, {}).get("schema"),
            identities.get(table_id, {}).get("table"),
        ) if part)
        for table_id in validated_ids
        if identities.get(table_id, {}).get("table")
    })
    concepts = _bounded_strings(
        [analysis.get("role"), *[
            item.get("concept") for item in
            (analysis.get("business_concept_evidence") or {}).get("hypotheses", [])
            if isinstance(item, dict) and item.get("table_id") in validated_ids
        ]],
        12,
    )
    semantic_shape = {
        "operation": str(analysis.get("operation") or "").strip()[:80],
        "measures": _bounded_strings(analysis.get("measures"), 12),
        "dimensions": _bounded_strings(analysis.get("dimensions"), 12),
        "formula_components": _bounded_strings(
            analysis.get("formula_components"), 16
        ),
        "evidence_requirements": _bounded_strings(
            analysis.get("evidence_requirements"), 12
        ),
        "ambiguities": _bounded_strings(analysis.get("ambiguities"), 8),
        **_semantic_descriptors(analysis),
    }
    return {
        "version": DICTIONARY_VERSION,
        "snapshot_id": snapshot_id,
        "question_fingerprint": question_fingerprint(question),
        "intent": str(analysis.get("role") or "unknown")[:500],
        "concepts": concepts,
        **semantic_shape,
        "tables": tables[:40],
        "columns": [],
        "operations": {"discovery": True},
        "evidence_status": "discovery_candidates_live_row_count_checked_business_role_unverified",
        "reusable_as_fact": False,
    }

def build_unresolved_dictionary(question, semantic_dictionary=None, snapshot_id=None):
    """Retain a compact intent even when current evidence cannot support a query."""
    intent_data = semantic_dictionary if isinstance(semantic_dictionary, dict) else {}
    return {
        "version": DICTIONARY_VERSION,
        "snapshot_id": snapshot_id,
        "question_fingerprint": question_fingerprint(question),
        "intent": str(intent_data.get("intent") or "unresolved")[:500],
        "concepts": _bounded_strings(intent_data.get("concepts"), 12),
        "operation": str(intent_data.get("operation") or "").strip()[:80],
        "measures": _bounded_strings(intent_data.get("measures"), 12),
        "dimensions": _bounded_strings(intent_data.get("dimensions"), 12),
        "formula_components": _bounded_strings(
            intent_data.get("formula_components"), 16
        ),
        "evidence_requirements": _bounded_strings(
            intent_data.get("evidence_requirements"), 12
        ),
        "ambiguities": _bounded_strings(intent_data.get("ambiguities"), 8),
        **_semantic_descriptors(intent_data),
        "tables": [],
        "columns": [],
        "operations": {},
        "evidence_status": "insufficient_evidence",
        "reusable_as_fact": False,
    }
