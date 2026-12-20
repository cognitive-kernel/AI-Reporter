from app.analysis.semantic_columns import classify_column


def test_classifies_business_roles_from_column_metadata():
    assert "customer" in classify_column({"column_name": "CustomerRef", "data_type": "int"})
    assert "product" in classify_column({"column_name": "ProductID", "data_type": "int"})
    assert "supplier" in classify_column({"column_name": "SupplierCode", "data_type": "nvarchar"})
    assert "warehouse" in classify_column({"column_name": "WarehouseRef", "data_type": "int"})
    assert "document" in classify_column({"column_name": "InvoiceNumber", "data_type": "nvarchar"})
    assert "amount" in classify_column({"column_name": "NetAmount", "data_type": "decimal"})
    assert "quantity" in classify_column({"column_name": "OrderQty", "data_type": "int"})
    assert "date" in classify_column({"column_name": "CreatedAt", "data_type": "datetime2"})
    assert "status" in classify_column({"column_name": "DocumentStatus", "data_type": "int"})


def test_does_not_infer_amount_or_quantity_from_numeric_type_alone():
    assert classify_column({"column_name": "InternalCode", "data_type": "int"}) == []


def test_classifies_persian_column_names():
    assert "customer" in classify_column({"column_name": "شناسه_مشتری", "data_type": "int"})
    assert "amount" in classify_column({"column_name": "مبلغ_نهایی", "data_type": "decimal"})
    assert "quantity" in classify_column({"column_name": "تعداد_کالا", "data_type": "int"})


def test_classifies_discount_and_tax_as_distinct_business_roles():
    discount = classify_column({"column_name": "DiscountAmount", "data_type": "decimal"})
    tax = classify_column({"column_name": "VATAmount", "data_type": "money"})
    persian_tax = classify_column({"column_name": "مبلغ_مالیات", "data_type": "decimal"})
    assert {"amount", "discount"} <= set(discount)
    assert {"amount", "tax"} <= set(tax)
    assert {"amount", "tax"} <= set(persian_tax)
