import math

import pytest

from app.services.errors import AssistantError
from app.services.sql_execution_engine import SqlExecutionEngine


@pytest.mark.parametrize("value", [1, 1.25, "2026-12-24", True, None])
def test_sql_parameters_accept_supported_scalar_values(value):
    assert SqlExecutionEngine._validate_query_parameters(
        "SELECT ? AS value", [value]
    ) == [value]


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_sql_parameters_reject_non_finite_floats(value):
    with pytest.raises(AssistantError, match="غیرمحدود"):
        SqlExecutionEngine._validate_query_parameters(
            "SELECT ? AS value", [value]
        )
