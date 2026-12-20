"""Name-independent column inspection.

This module intentionally does not assign business roles. A SQL type or an
identifier's spelling cannot establish that a value represents sales, money,
customers, products, or any other business concept. Generic shape features are
collected by the profiler and interpreted in the context of the whole database.
"""


def classify_column(column):
    """Compatibility shim: semantic role classification is deliberately disabled."""
    return []
