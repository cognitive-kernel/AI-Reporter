import math

import pytest

from app.services.errors import AssistantError
from app.services.sql_execution_engine import SqlExecutionEngine


def test_sql_parameters_accept_finite_numeric_values():
    values = [1, 1.25, "2026-12-24", True, None]
    assert SqlExecutionEngine._validate_query_parameters(
        "SELECT ? AS value", values[:1]
    ) == [1]


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_sql_parameters_reject_non_finite_floats(value):
    with pytest.raises(AssistantError, match="غیرمحدود"):
        SqlExecutionEngine._validate_query_parameters(
            "SELECT ? AS value", [value]
        )
