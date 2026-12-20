import json

import pytest

from app.analysis.business_rule_intent import (
    BusinessRuleIntentError,
    parse_business_rule_intent,
)


RULES = [
    {"id": 7, "candidate_name": "approved_sales"},
    {"id": 11, "candidate_name": "net_sales"},
]


def _payload(items):
    return json.dumps({"rules": items})


def test_intent_parser_requires_complete_high_confidence_classification():
    result = parse_business_rule_intent(_payload([
        {"id": 11, "relevance": "not_relevant", "confidence": "high",
         "reason": "Different metric and grain."},
        {"id": 7, "relevance": "relevant", "confidence": "high",
         "reason": "Same approved metric and required status."},
    ]), RULES)

    assert result["relevant_rule_ids"] == [7]
    assert [item["id"] for item in result["rules"]] == [7, 11]
    assert result["business_meaning_validated"] is False


@pytest.mark.parametrize("item", [
    {"id": 7, "relevance": "uncertain", "confidence": "high", "reason": "Ambiguous."},
    {"id": 7, "relevance": "relevant", "confidence": "medium", "reason": "Possible match."},
])
def test_intent_parser_fails_closed_on_uncertain_relevance(item):
    other = {"id": 11, "relevance": "not_relevant", "confidence": "high",
             "reason": "Different metric."}
    with pytest.raises(BusinessRuleIntentError, match="uncertain"):
        parse_business_rule_intent(_payload([item, other]), RULES)


def test_intent_parser_rejects_missing_duplicate_or_unknown_rule_ids():
    valid = {"id": 7, "relevance": "relevant", "confidence": "high", "reason": "Match."}
    with pytest.raises(BusinessRuleIntentError, match="coverage"):
        parse_business_rule_intent(_payload([valid]), RULES)
    with pytest.raises(BusinessRuleIntentError, match="rule_id"):
        parse_business_rule_intent(_payload([valid, valid]), RULES)


def test_intent_parser_rejects_malformed_or_extra_fields():
    with pytest.raises(BusinessRuleIntentError):
        parse_business_rule_intent("not-json", RULES)
    valid = {"id": 7, "relevance": "relevant", "confidence": "high",
             "reason": "Match."}
    other = {"id": 11, "relevance": "not_relevant", "confidence": "high",
             "reason": "Different."}
    with pytest.raises(BusinessRuleIntentError, match="trailing_content"):
        parse_business_rule_intent(_payload([valid, other]) + " trailing", RULES)
    extra = {"id": 7, "relevance": "relevant", "confidence": "high",
             "reason": "Match.", "sql": "SELECT 1"}
    other = {"id": 11, "relevance": "not_relevant", "confidence": "high",
             "reason": "Different."}
    with pytest.raises(BusinessRuleIntentError, match="item_shape"):
        parse_business_rule_intent(_payload([extra, other]), RULES)
