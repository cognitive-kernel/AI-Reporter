import pytest

from decimal import Decimal

from app.analysis.multi_source_reconciliation import (
    aggregate_confirmed_source_results,
    describe_aggregate_output_candidates,
    reconcile_source_semantics,
)


FIELDS = {
    "unit": "piece",
    "currency": "USD",
    "scale": "1",
    "time_grain": "month",
    "measure_grain": "invoice_line",
}


def _results(overrides=None):
    overrides = overrides or {}
    results = []
    for index in range(2):
        descriptors = {
            key: {"value": value, "validated": True}
            for key, value in FIELDS.items()
        }
        descriptors.update(overrides.get(index, {}))
        results.append({
            "status": "success",
            "result": {"semantic_dictionary": descriptors},
        })
    return results


def test_allows_comparison_only_when_all_validated_descriptors_match():
    result = reconcile_source_semantics(_results())

    assert result["status"] == "compatible"
    assert result["aggregation_allowed"] is True
    assert result["comparable_source_count"] == 2


@pytest.mark.parametrize("field", list(FIELDS))
def test_blocks_comparison_when_a_descriptor_is_missing_or_unvalidated(field):
    result = reconcile_source_semantics(_results({
        1: {field: {"value": FIELDS[field], "validated": False}}
    }))

    assert result["status"] == "requires_validation"
    assert result["aggregation_allowed"] is False
    assert result["dimensions"][field]["status"] == "unverified"


def test_blocks_comparison_when_validated_units_or_other_descriptors_differ():
    result = reconcile_source_semantics(_results({
        1: {"unit": {"value": "kg", "validated": True}}
    }))

    assert result["aggregation_allowed"] is False
    assert result["dimensions"]["unit"]["status"] == "mismatch"


def test_requires_two_successful_sources():
    result = reconcile_source_semantics([{"status": "success", "result": {}}])

    assert result["status"] == "insufficient_sources"
    assert result["aggregation_allowed"] is False


def test_model_claims_without_validation_never_enable_aggregation():
    results = _results()
    results[0]["result"]["semantic_dictionary"]["currency"]["validated"] = False

    result = reconcile_source_semantics(results)

    assert result["aggregation_allowed"] is False
    assert result["model_claims_are_evidence"] is False



def _aggregate_results():
    return [
        {
            "source_id": "source-a",
            "display_name": "North",
            "status": "success",
            "source": {"host": "sql01", "port": 1433, "database": "North"},
            "snapshot_id": 11,
            "result": {
                "sql": (
                    "SELECT [Month] AS [Month], SUM([Amount]) AS [Total] "
                    "FROM [dbo].[Rows] GROUP BY [Month]"
                ),
                "data": {
                    "columns": ["Month", "Total"],
                    "rows": [
                        {"Month": "2026-01", "Total": Decimal("100.25")},
                        {"Month": "2026-02", "Total": Decimal("25")},
                    ],
                    "row_count": 2,
                    "truncated": False,
                },
                "provenance": {
                    "source": {"host": "sql01", "port": 1433, "database": "North"},
                    "snapshot_id": 11,
                    "sql": (
                        "SELECT [Month] AS [Month], SUM([Amount]) AS [Total] "
                        "FROM [dbo].[Rows] GROUP BY [Month]"
                    ),
                    "execution": {
                        "row_count": 2, "truncated": False,
                        "returned_columns": ["Month", "Total"],
                    },
                },
                "semantic_dictionary": {
                    "unit": {"value": "USD", "validated": False}
                },
            },
        },
        {
            "source_id": "source-b",
            "display_name": "South",
            "status": "success",
            "source": {"host": "sql02", "port": 1433, "database": "South"},
            "snapshot_id": 22,
            "result": {
                "sql": (
                    "SELECT [Period] AS [Period], SUM([Net]) AS [SumValue] "
                    "FROM [dbo].[Ledger] GROUP BY [Period]"
                ),
                "data": {
                    "columns": ["Period", "SumValue"],
                    "rows": [
                        {"Period": "2026-01", "SumValue": Decimal("50.75")},
                        {"Period": "2026-03", "SumValue": Decimal("40")},
                    ],
                    "row_count": 2,
                    "truncated": False,
                },
                "provenance": {
                    "source": {"host": "sql02", "port": 1433, "database": "South"},
                    "snapshot_id": 22,
                    "sql": (
                        "SELECT [Period] AS [Period], SUM([Net]) AS [SumValue] "
                        "FROM [dbo].[Ledger] GROUP BY [Period]"
                    ),
                    "execution": {
                        "row_count": 2, "truncated": False,
                        "returned_columns": ["Period", "SumValue"],
                    },
                },
                "semantic_dictionary": {
                    "unit": {"value": "USD", "validated": True}
                },
            },
        },
    ]


def _aggregation_contract():
    return {
        "measure_label": "Net amount",
        "disjoint_sources_confirmed": True,
        "disjointness_note": "Each database owns a separate regional partition.",
        "source_mappings": [
            {
                "source_id": "source-a",
                "measure_column": "Total",
                "dimension_columns": {"month": "Month"},
                "unit": "currency_amount",
                "currency": "USD",
                "scale": "1",
                "time_grain": "month",
                "measure_grain": "invoice_line",
                "confirmation_note": "Confirmed against the North data definition.",
            },
            {
                "source_id": "source-b",
                "measure_column": "SumValue",
                "dimension_columns": {"month": "Period"},
                "unit": "currency_amount",
                "currency": "USD",
                "scale": "1",
                "time_grain": "month",
                "measure_grain": "invoice_line",
                "confirmation_note": "Confirmed against the South data definition.",
            },
        ],
    }


def test_aggregates_confirmed_sql_sum_results_and_preserves_source_contributions():
    result = aggregate_confirmed_source_results(
        _aggregate_results(),
        ["source-a", "source-b"],
        _aggregation_contract(),
    )

    assert result["status"] == "aggregated"
    assert result["aggregation_allowed"] is True
    assert result["total"] == "216.00"
    assert result["row_count"] == 3
    january = next(row for row in result["rows"] if row["month"] == "2026-01")
    assert january["Net amount"] == "151.00"
    assert january["source_count"] == 2
    assert january["source_contributions"] == [
        {"source_id": "source-a", "value": "100.25"},
        {"source_id": "source-b", "value": "50.75"},
    ]
    assert len(result["source_summaries"]) == 2
    assert result["model_claims_are_evidence"] is False


def test_blocks_aggregation_without_user_attested_disjoint_source_partitions():
    contract = _aggregation_contract()
    contract["disjoint_sources_confirmed"] = False

    result = aggregate_confirmed_source_results(
        _aggregate_results(), ["source-a", "source-b"], contract
    )

    assert result["aggregation_allowed"] is False
    assert result["execution_status"] == "not_performed"
    assert "not been confirmed as disjoint" in result["reason"]


@pytest.mark.parametrize("field", [
    "unit", "currency", "scale", "time_grain", "measure_grain",
])
def test_blocks_aggregation_when_user_confirmed_source_descriptors_differ(field):
    contract = _aggregation_contract()
    contract["source_mappings"][1][field] = "different"

    result = aggregate_confirmed_source_results(
        _aggregate_results(), ["source-a", "source-b"], contract
    )

    assert result["aggregation_allowed"] is False
    assert field in result["reason"]


def test_blocks_aggregation_when_source_query_is_truncated():
    results = _aggregate_results()
    results[1]["result"]["data"]["truncated"] = True

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert result["failed_source_id"] == "source-b"
    assert "truncated" in result["reason"]


def test_blocks_aggregation_when_mapped_measure_is_not_a_direct_sql_sum():
    results = _aggregate_results()
    results[0]["result"]["sql"] = (
        "SELECT [Month] AS [Month], AVG([Amount]) AS [Total] "
        "FROM [dbo].[Rows] GROUP BY [Month]"
    )
    results[0]["result"]["provenance"]["sql"] = results[0]["result"]["sql"]

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert result["failed_source_id"] == "source-a"
    assert "direct SQL SUM" in result["reason"]


def test_blocks_duplicate_registered_database_even_with_distinct_source_ids():
    results = _aggregate_results()
    results[1]["source"] = dict(results[0]["source"])

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert "registered more than once" in result["reason"]


def test_blocks_duplicate_group_rows_within_one_source():
    results = _aggregate_results()
    results[0]["result"]["data"]["rows"].append(
        {"Month": "2026-01", "Total": Decimal("5")}
    )
    results[0]["result"]["data"]["row_count"] = 3
    results[0]["result"]["provenance"]["execution"]["row_count"] = 3

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert "duplicate dimension groups" in result["reason"]


def test_model_validated_dictionary_cannot_replace_user_aggregation_contract():
    results = _aggregate_results()
    for item in results:
        item["result"]["semantic_dictionary"] = {
            field: {"value": value, "validated": True}
            for field, value in FIELDS.items()
        }

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], None
    )

    assert result["aggregation_allowed"] is False
    assert "explicit aggregation contract" in result["reason"]



def test_blocks_aggregation_when_sql_provenance_points_to_another_database():
    results = _aggregate_results()
    results[1]["result"]["provenance"]["source"]["database"] = "UnrelatedDatabase"

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert result["failed_source_id"] == "source-b"
    assert "identity does not match" in result["reason"]


def test_blocks_aggregation_when_sql_provenance_snapshot_is_stale():
    results = _aggregate_results()
    results[0]["result"]["provenance"]["snapshot_id"] = 99

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert result["failed_source_id"] == "source-a"
    assert "snapshot does not match" in result["reason"]


def test_blocks_aggregation_without_provenance():
    results = _aggregate_results()
    results[1]["result"].pop("provenance")

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert result["failed_source_id"] == "source-b"
    assert "no auditable SQL provenance" in result["reason"]


def test_blocks_output_label_collisions_with_reserved_provenance_fields():
    contract = _aggregation_contract()
    contract["measure_label"] = "source_count"

    result = aggregate_confirmed_source_results(
        _aggregate_results(), ["source-a", "source-b"], contract
    )

    assert result["aggregation_allowed"] is False
    assert "unique and non-reserved" in result["reason"]



def test_rejects_non_select_source_query_before_aggregation():
    results = _aggregate_results()
    results[0]["result"]["sql"] = "UPDATE dbo.Rows SET Amount = 0"
    results[0]["result"]["provenance"]["sql"] = results[0]["result"]["sql"]

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert result["failed_source_id"] == "source-a"
    assert "Only SELECT" in result["reason"]


def test_aggregates_scalar_sum_outputs_when_no_dimensions_are_requested():
    results = _aggregate_results()
    for item in results:
        item["result"]["sql"] = (
            "SELECT SUM([Amount]) AS [Total] FROM [dbo].[Rows]"
        )
        item["result"]["provenance"]["sql"] = item["result"]["sql"]
        item["result"]["data"] = {
            "columns": ["Total"],
            "rows": [{"Total": Decimal("12.5")}],
            "row_count": 1,
            "truncated": False,
        }
        item["result"]["provenance"]["execution"] = {
            "row_count": 1,
            "truncated": False,
            "returned_columns": ["Total"],
        }
    contract = _aggregation_contract()
    contract["source_mappings"] = [
        {**mapping, "dimension_columns": {}, "measure_column": "Total"}
        for mapping in contract["source_mappings"]
    ]

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], contract
    )

    assert result["aggregation_allowed"] is True
    assert result["total"] == "25.0"
    assert result["dimensions"] == []
    assert result["row_count"] == 1
    assert result["rows"][0]["source_count"] == 2


def test_blocks_non_finite_measure_values():
    results = _aggregate_results()
    results[0]["result"]["data"]["rows"][0]["Total"] = float("nan")

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert result["failed_source_id"] == "source-a"
    assert "non-finite" in result["reason"]



def test_text_dimensions_differing_only_by_case_are_not_merged():
    results = _aggregate_results()
    results[0]["result"]["data"]["rows"][0]["Month"] = "JAN"
    results[1]["result"]["data"]["rows"][0]["Period"] = "jan"

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is True
    assert result["row_count"] == 4
    assert sorted(row["month"] for row in result["rows"]) == [
        "2026-02", "2026-03", "JAN", "jan"
    ]
    assert sum(row["source_count"] for row in result["rows"]) == 4


def test_blocks_sql_with_duplicate_output_aliases():
    results = _aggregate_results()
    results[0]["result"]["sql"] = (
        "SELECT [Month] AS [Month], SUM([Amount]) AS [Total], "
        "SUM([Amount]) AS [total] FROM [dbo].[Rows] GROUP BY [Month]"
    )
    results[0]["result"]["provenance"]["sql"] = results[0]["result"]["sql"]

    result = aggregate_confirmed_source_results(
        results, ["source-a", "source-b"], _aggregation_contract()
    )

    assert result["aggregation_allowed"] is False
    assert result["failed_source_id"] == "source-a"
    assert "duplicate output aliases" in result["reason"]



def test_describes_sum_and_grouped_dimension_aliases_from_sql_ast():
    candidates = describe_aggregate_output_candidates({
        "sql": (
            "SELECT [Month] AS [Month], SUM([Amount]) AS [NetTotal], "
            "COUNT(*) AS [RowCount] FROM [dbo].[Rows] GROUP BY [Month]"
        )
    })

    assert candidates["status"] == "available"
    assert candidates["sum_aliases"] == ["NetTotal"]
    assert candidates["dimension_aliases"] == ["Month"]
    assert candidates["unsupported_aggregate_aliases"] == ["RowCount"]
    assert candidates["grouped"] is True
    assert candidates["model_claims_are_evidence"] is False


@pytest.mark.parametrize("sql", [None, "", "UPDATE dbo.Rows SET Amount=0"])
def test_unavailable_or_non_select_sql_does_not_produce_aggregation_candidates(sql):
    candidates = describe_aggregate_output_candidates({"sql": sql})

    assert candidates["status"] == "unavailable"
    assert candidates["sum_aliases"] == []
    assert candidates["dimension_aliases"] == []
