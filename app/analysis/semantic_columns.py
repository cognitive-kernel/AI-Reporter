"""Conservative semantic classification of SQL Server columns from metadata only."""
import re

ROLE_TERMS = {
    "customer": {"customer", "client", "buyer", "debtor", "مشتری", "خریدار"},
    "product": {"product", "item", "material", "goods", "کالا", "محصول", "اقلام", "جنس"},
    "supplier": {"supplier", "vendor", "provider", "فروشنده", "تامین", "تأمین"},
    "warehouse": {"warehouse", "store", "location", "انبار", "مکان", "محل"},
    "document": {"invoice", "order", "document", "voucher", "factor", "سند", "فاکتور", "سفارش"},
    "amount": {"amount", "fee", "price", "total", "net", "gross", "debit", "credit",
               "مبلغ", "قیمت", "جمع", "بدهکار", "بستانکار"},
    "discount": {"discount", "rebate", "تخفیف"},
    "tax": {"tax", "vat", "مالیات", "عوارض"},
    "quantity": {"quantity", "qty", "count", "number", "مقدار", "تعداد", "وزن"},
    "date": {"date", "datetime", "time", "تاریخ", "زمان"},
    "status": {"status", "state", "type", "وضعیت", "حالت", "نوع"},
}

DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time"}
NUMERIC_TYPES = {"tinyint", "smallint", "int", "bigint", "decimal", "numeric",
                 "money", "smallmoney", "float", "real"}


def classify_column(column):
    """Return conservative role labels supported by column name and SQL type."""
    name = str(column.get("column_name") or column.get("column") or "")
    normalized = name.replace("ي", "ی").replace("ك", "ک")
    normalized = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", normalized)
    normalized = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", normalized)
    tokens = set(re.findall(r"[\w]+", normalized.replace("_", " ").casefold()))
    data_type = str(column.get("data_type") or "").casefold()
    roles = []
    for role, terms in ROLE_TERMS.items():
        if tokens & terms:
            roles.append(role)
    if data_type in DATE_TYPES and "date" not in roles:
        roles.append("date")
    # Numeric type alone is not enough to call a column an amount or quantity.
    if data_type not in NUMERIC_TYPES and "amount" in roles:
        roles.remove("amount")
    if data_type not in NUMERIC_TYPES and "quantity" in roles:
        roles.remove("quantity")
    return sorted(roles)
