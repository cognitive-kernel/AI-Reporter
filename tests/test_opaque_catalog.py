import pytest

from app.analysis.opaque_catalog import OpaqueCatalog, OpaqueCatalogError


@pytest.fixture
def snapshot():
    return {
        "catalog": {
            "objects": [
                {"schema_name": "secret_schema", "name": "x9", "type_desc": "USER_TABLE"},
                {"schema_name": "secret_schema", "name": "y2", "type_desc": "USER_TABLE"},
            ],
            "table_details": [],
            "columns": [
                {"schema_name": "secret_schema", "object_name": "x9", "column_name": "q"},
                {"schema_name": "secret_schema", "object_name": "x9", "column_name": "r"},
                {"schema_name": "secret_schema", "object_name": "y2", "column_name": "q"},
            ],
        }
    }


def test_catalog_identifiers_are_stable_and_removed_from_context(snapshot):
    first = OpaqueCatalog(snapshot)
    second = OpaqueCatalog(snapshot)
    payload = {
        "objects": ["secret_schema.x9", "secret_schema.y2"],
        "columns": ["x9.q", "x9.r", "y2.q"],
    }
    projected = first.anonymize(payload)
    assert projected == second.anonymize(payload)
    serialized = str(projected)
    for identifier in ("secret_schema", "x9", "y2", "q", "r"):
        assert identifier not in serialized
    assert "O" in serialized


def test_repeated_column_names_use_one_opaque_token_and_restore_by_alias(snapshot):
    catalog = OpaqueCatalog(snapshot)
    first_table = catalog.table_to_id[("secret_schema", "x9")]
    second_table = catalog.table_to_id[("secret_schema", "y2")]
    schema_id = catalog.identifier_to_id["secret_schema"]
    first_q = catalog.column_to_id[("secret_schema", "x9", "q")]
    first_r = catalog.column_to_id[("secret_schema", "x9", "r")]
    second_q = catalog.column_to_id[("secret_schema", "y2", "q")]
    assert first_q == second_q

    sql = (
        f"SELECT a.{first_q}, b.{second_q} "
        f"FROM {schema_id}.{first_table} AS a "
        f"JOIN {schema_id}.{second_table} AS b ON a.{first_r} = b.{second_q}"
    )
    restored = catalog.restore_sql(sql)
    normalized = restored.casefold()
    assert "secret_schema.x9" in normalized
    assert "secret_schema.y2" in normalized
    assert "a.q" in normalized
    assert "a.r" in normalized
    assert "b.q" in normalized


def test_restore_sql_rejects_unknown_opaque_identifier(snapshot):
    catalog = OpaqueCatalog(snapshot)
    with pytest.raises(OpaqueCatalogError, match="Unknown opaque table"):
        catalog.restore_sql("SELECT 1 FROM [O99999]")


def test_restore_sql_rejects_real_catalog_identifiers(snapshot):
    catalog = OpaqueCatalog(snapshot)
    with pytest.raises(OpaqueCatalogError, match="real table identifier"):
        catalog.restore_sql("SELECT 1 FROM [secret_schema].[x9]")



def test_restore_sql_rejects_real_schema_name(snapshot):
    catalog = OpaqueCatalog(snapshot)
    table_id = catalog.table_to_id[("secret_schema", "x9")]
    with pytest.raises(OpaqueCatalogError, match="Schema reference is not an opaque identifier"):
        catalog.restore_sql(f"SELECT 1 FROM secret_schema.{table_id}")



def test_only_base_tables_and_views_are_queryable_opaque_objects():
    snapshot = {
        "catalog": {
            "objects": [
                {"schema_name": "dbo", "name": "p_report", "type": "P",
                 "type_desc": "SQL_STORED_PROCEDURE"},
                {"schema_name": "dbo", "name": "f_metric", "type": "FN",
                 "type_desc": "SQL_SCALAR_FUNCTION"},
            ],
            "table_details": [{"schema_name": "dbo", "table_name": "t_data"}],
            "view_details": [{"schema_name": "reporting", "table_name": "v_data"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "t_data", "column_name": "id"},
                {"schema_name": "reporting", "object_name": "v_data", "column_name": "amount"},
                {"schema_name": "dbo", "object_name": "p_report", "column_name": "output"},
            ],
            "procedure_result_columns": [{
                "schema_name": "dbo", "object_name": "p_report", "column_name": "result_value",
            }],
            "function_signatures": [{
                "schema_name": "dbo", "object_name": "f_metric", "parameter_name": "@private_arg",
            }],
        }
    }

    catalog = OpaqueCatalog(snapshot)

    assert ("dbo", "t_data") in catalog.table_to_id
    assert ("reporting", "v_data") in catalog.table_to_id
    assert ("dbo", "p_report") not in catalog.table_to_id
    assert ("dbo", "f_metric") not in catalog.table_to_id
    assert ("dbo", "p_report", "output") not in catalog.column_to_id
    opaque_metadata = catalog.anonymize("p_report result_value @private_arg")
    assert "p_report" not in opaque_metadata
    assert "result_value" not in opaque_metadata
    assert "@private_arg" not in opaque_metadata
    opaque_procedure = catalog.anonymize("p_report")
    assert opaque_procedure != "p_report"
    with pytest.raises(OpaqueCatalogError, match="missing or has an ambiguous schema"):
        catalog.restore_sql(f"SELECT 1 FROM {opaque_procedure}")



def test_module_ast_external_identifiers_are_opaque_to_model_context():
    snapshot = {
        "catalog": {
            "objects": [],
            "columns": [],
            "database": {"name": "LocalDb"},
        },
        "module_analysis": {
            "modules": [{
                "schema": "dbo",
                "name": "p_cross_database_report",
                "tables": [{
                    "schema": "external_schema",
                    "database": "ExternalDb",
                    "name": "ExternalLedger",
                    "qualified_name": "ExternalDb.external_schema.ExternalLedger",
                }],
                "columns": [{
                    "schema": "external_schema",
                    "database": "ExternalDb",
                    "table": "ExternalLedger",
                    "name": "PrivateCustomerId",
                }],
                "projections": [{
                    "alias": "PrivateAmount",
                    "expression": "SUM([ExternalLedger].[PrivateAmount])",
                    "source_columns": [{
                        "schema": "external_schema",
                        "database": "ExternalDb",
                        "table": "ExternalLedger",
                        "column": "PrivateAmount",
                    }],
                }],
                "join_evidence": [{
                    "target_table": "ExternalDb.external_schema.ExternalLedger",
                    "target_alias": "ledger",
                    "condition": "[ledger].[PrivateCustomerId] = [x].[Id]",
                }],
                "catalog_dependencies": [],
            }],
        },
    }

    catalog = OpaqueCatalog(snapshot)
    masked = catalog.anonymize(
        "ExternalDb external_schema ExternalLedger PrivateCustomerId PrivateAmount"
    )

    assert "ExternalDb" not in masked
    assert "external_schema" not in masked
    assert "ExternalLedger" not in masked
    assert "PrivateCustomerId" not in masked
    assert "PrivateAmount" not in masked
    assert "ExternalDb" in catalog.restore_text(masked)
