"""Strict semantic relevance gate for owner-approved business rules.

The model classifies every current-schema approved rule before SQL planning.
Uncertain or incomplete classifications fail closed; this module never compiles
or executes SQL and its output is not evidence that a rule is commercially true.
"""
from __future__ import annotations

import json
import re


class BusinessRuleIntentError(ValueError):
    """Raised when approved-rule relevance cannot be classified safely."""


def build_business_rule_intent_messages(question: str, approved_rules: list[dict]) -> list[dict]:
    rules = [
        {
            "id": item["id"],
            "name": str(item.get("candidate_name") or "")[:120],
            "definition": item.get("definition"),
            "compiler_status": item.get("compiler_status"),
            "compiler_reason": str(item.get("compiler_reason") or "")[:160],
        }
        for item in approved_rules
    ]
    serialized_rules = json.dumps(rules, ensure_ascii=False, default=str)
    if len(serialized_rules) > 24000:
        raise BusinessRuleIntentError("business_rule_intent_context_budget_exceeded")
    return [
        {
            "role": "system",
            "content": (
                "You are a conservative semantic intent classifier for a SQL Server reporting system. "
                "Do not generate SQL. Classify EVERY supplied approved business rule against the user's "
                "requested business meaning, even when the user's words differ from table or column names. "
                "Compare the requested metric/calculation, scope, grain, status and other conditions, "
                "effective date, unit, and currency. A rule is relevant when its approved definition is "
                "needed to answer the requested metric, including a semantic equivalent or a calculation "
                "whose components map to that definition. Do not mark a rule relevant merely because a "
                "column name or broad topic overlaps. Use uncertain if the question or definition does "
                "not allow a confident distinction. Use not_relevant only when there is clear semantic "
                "mismatch. Confidence must be high only when the classification is well-supported; "
                "otherwise use medium or low. Return ONLY JSON exactly shaped as "
                '{"rules":[{"id":1,"relevance":"relevant|not_relevant|uncertain",'
                '"confidence":"high|medium|low","reason":"brief evidence-based reason"}]}. '
                "Include every supplied rule exactly once, preserve its integer ID, and add no keys. "
                "Do not invent business facts, infer missing units/currencies, or treat approval as proof "
                "that the rule is objectively correct."
            ),
        },
        {
            "role": "user",
            "content": (
                "User question:\n" + str(question) + "\n\n"
                "Current-schema owner-approved rules:\n"
                + json.dumps(rules, ensure_ascii=False, default=str)
            ),
        },
    ]


def parse_business_rule_intent(raw: str, approved_rules: list[dict]) -> dict:
    text = str(raw or "").strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    start = text.find("{")
    if start < 0:
        raise BusinessRuleIntentError("business_rule_intent_json_missing")
    try:
        payload, end = json.JSONDecoder().raw_decode(text[start:])
        if text[start + end:].strip():
            raise BusinessRuleIntentError("business_rule_intent_trailing_content")
    except json.JSONDecodeError as exc:
        raise BusinessRuleIntentError("business_rule_intent_json_invalid") from exc
    if not isinstance(payload, dict) or set(payload) != {"rules"}:
        raise BusinessRuleIntentError("business_rule_intent_shape_invalid")
    items = payload["rules"]
    if not isinstance(items, list):
        raise BusinessRuleIntentError("business_rule_intent_rules_invalid")
    expected = {
        item.get("id") for item in approved_rules
        if isinstance(item, dict) and isinstance(item.get("id"), int)
        and not isinstance(item.get("id"), bool)
    }
    if len(expected) != len(approved_rules) or len(items) != len(expected):
        raise BusinessRuleIntentError("business_rule_intent_rule_coverage_incomplete")
    seen = set()
    normalized = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {
            "id", "relevance", "confidence", "reason"
        }:
            raise BusinessRuleIntentError("business_rule_intent_item_shape_invalid")
        rule_id = item.get("id")
        if (
            isinstance(rule_id, bool) or not isinstance(rule_id, int)
            or rule_id not in expected or rule_id in seen
        ):
            raise BusinessRuleIntentError("business_rule_intent_rule_id_invalid")
        seen.add(rule_id)
        relevance = item.get("relevance")
        confidence = item.get("confidence")
        reason = item.get("reason")
        if relevance not in {"relevant", "not_relevant", "uncertain"}:
            raise BusinessRuleIntentError("business_rule_intent_relevance_invalid")
        if confidence not in {"high", "medium", "low"}:
            raise BusinessRuleIntentError("business_rule_intent_confidence_invalid")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 300:
            raise BusinessRuleIntentError("business_rule_intent_reason_invalid")
        if confidence != "high" or relevance == "uncertain":
            raise BusinessRuleIntentError("business_rule_intent_uncertain")
        normalized.append({
            "id": rule_id,
            "relevance": relevance,
            "confidence": confidence,
            "reason": reason.strip(),
        })
    if seen != expected:
        raise BusinessRuleIntentError("business_rule_intent_rule_coverage_incomplete")
    normalized.sort(key=lambda item: item["id"])
    return {
        "rules": normalized,
        "relevant_rule_ids": [
            item["id"] for item in normalized if item["relevance"] == "relevant"
        ],
        "method": "llm_pre_sql_semantic_classification",
        "business_meaning_validated": False,
    }
