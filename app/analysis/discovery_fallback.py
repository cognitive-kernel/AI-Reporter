"""Fail-closed fallback for semantic discovery.

Business concepts are not selected from a fixed question-word dictionary. When
model-assisted, data-backed discovery cannot identify a candidate, this module
abstains rather than mapping a phrase such as "sales" to a pre-labelled role.
"""
def build_discovery_fallback(question, concept_evidence, limit=10):
    """Do not fabricate concept candidates from fixed vocabulary mappings."""
    del question, concept_evidence
    if int(limit) < 1:
        raise ValueError("limit must be positive")
    return None
