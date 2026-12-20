from app.analysis.semantic_columns import classify_column


def test_column_names_and_types_never_assign_predefined_business_roles():
    examples = [
        {"column_name": "SalesAmount", "data_type": "decimal"},
        {"column_name": "CustomerRef", "data_type": "int"},
        {"column_name": "مبلغ_فروش", "data_type": "decimal"},
        {"column_name": "CreatedAt", "data_type": "datetime2"},
    ]
    assert all(classify_column(column) == [] for column in examples)


def test_opaque_column_does_not_receive_a_guessed_role():
    assert classify_column({"column_name": "X_001", "data_type": "decimal"}) == []
