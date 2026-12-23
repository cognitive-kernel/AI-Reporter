"""Evidence-backed validation of numeric claims in generated answers."""
from app.analysis.claim_validation import validate_numeric_claims, safe_result_summary


class ClaimValidator:
    def validate(self, answer: str, query_result: dict) -> dict:
        return validate_numeric_claims(answer, query_result)

    def safe_fallback(self, query_result: dict) -> str:
        return safe_result_summary(query_result)
