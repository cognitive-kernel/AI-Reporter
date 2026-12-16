import json
import re

from app.analysis.business_glossary import expand_business_terms


GLOBAL_CATEGORIES = (
    "database", "schemas", "principals", "role_memberships", "permissions",
    "sequences", "types", "table_types", "xml_schema_collections",
    "partition_schemes", "fulltext_indexes", "database_triggers"
)
TABLE_CATEGORIES = (
    "columns", "table_details", "primary_keys", "unique_constraints", "check_constraints",
    "default_constraints", "indexes", "modules", "triggers", "synonyms",
    "extended_properties", "external_tables"
)


def _tokens(value):
    text = str(value).replace("ي", "ی").replace("ك", "ک")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    text = text.replace("_", " ").replace("-", " ")
    normalized = text.casefold()
    return {token for token in re.findall(r"[\w]+", normalized) if len(token) > 1}


def _object_key(row):
    name = row.get("object_name") or row.get("table_name") or row.get("name", "")
    return (str(row.get("schema_name", row.get("parent_schema", ""))).casefold(),
            str(name).casefold())


def _redact_module_literals(value):
    return re.sub(r"N?'(?:''|[^'])*'", "'[redacted]'", str(value), flags=re.IGNORECASE)


class SchemaRetriever:
    """Lexical schema retrieval; full catalog remains persisted in the local snapshot."""
    def __init__(self, max_objects=16, max_index_entries=1500):
        self.max_objects = max_objects
        self.max_index_entries = max_index_entries

    def retrieve(self, snapshot, question):
        catalog = snapshot.get("catalog", {})
        objects = catalog.get("objects", [])
        columns = catalog.get("columns", [])
        question_tokens = _tokens(question)
        synonym_groups = (
            {"فروش", "فروشی", "فاکتور", "فاکتوری", "فروخته", "sales", "sale", "invoice", "invoices", "order", "orders"},
            {"موجودی", "مانده", "انبار", "stock", "inventory", "onhand", "balance", "quantity", "qty"},
            {"پیچ", "مهره", "واشر", "bolt", "screw", "nut", "washer"},
            {"خرید", "خریداری", "purchase", "purchases", "procurement"},
        )
        expanded_tokens = set(question_tokens)
        for group in synonym_groups:
            if question_tokens & group:
                expanded_tokens.update(group)
        columns_by_object = {}
        for column in columns:
            columns_by_object.setdefault(_object_key(column), []).append(column)

        ranked = []
        for obj in objects:
            key = _object_key(obj)
            searchable = _tokens(" ".join([
                str(obj.get("schema_name", "")), str(obj.get("name", "")),
                str(obj.get("type_desc", "")),
                " ".join(str(item.get("column_name", ""))
                         for item in columns_by_object.get(key, []))
            ]))
            name_tokens = _tokens(obj.get("name", ""))
            score = sum(
                12 if token in name_tokens else
                6 if token in searchable else
                3 if any(candidate.startswith(token) or token.startswith(candidate)
                         for candidate in searchable) else 0
                for token in expanded_tokens
            )
            ranked.append((score, key, obj))
        ranked.sort(key=lambda item: (item[0], str(item[1])), reverse=True)
        if ranked and any(item[0] for item in ranked):
            chosen = [item for item in ranked if item[0]][:self.max_objects]
        else:
            chosen = ranked[:min(self.max_objects, 25)]
        selected = {item[1] for item in chosen}
        result = {
            "object_index": [
                {"schema_name": item.get("schema_name"), "name": item.get("name"),
                 "type_desc": item.get("type_desc")}
                for item in objects
            ],
            "relevant_objects": [item[2] for item in chosen],
            "relevant_columns": [
                column for column in columns if _object_key(column) in selected
            ]
        }
        for category in GLOBAL_CATEGORIES:
            if category in catalog:
                result[category] = catalog[category]
        for category in TABLE_CATEGORIES:
            if category not in catalog:
                continue
            filtered = []
            for row in catalog[category]:
                if category == "triggers" and row.get("parent_table"):
                    key = (str(row.get("parent_schema", "")).casefold(),
                           str(row.get("parent_table", "")).casefold())
                else:
                    key = _object_key(row)
                if key in selected:
                    copied = dict(row)
                    if category == "modules" and copied.get("definition"):
                        copied["definition"] = _redact_module_literals(copied["definition"])
                    filtered.append(copied)
            result[category] = filtered
        if "foreign_keys" in catalog:
            result["foreign_keys"] = [
                row for row in catalog["foreign_keys"]
                if (str(row.get("parent_schema", "")).casefold(),
                    str(row.get("parent_table", "")).casefold()) in selected
                or (str(row.get("referenced_schema", "")).casefold(),
                    str(row.get("referenced_table", "")).casefold()) in selected
            ]
        if "dependencies" in catalog:
            result["dependencies"] = [
                row for row in catalog["dependencies"]
                if (str(row.get("referencing_schema", "")).casefold(),
                    str(row.get("referencing_object", "")).casefold()) in selected
            ]
        return result

    @staticmethod
    def to_prompt_json(retrieved, max_chars=90000):
        compact = dict(retrieved)
        compact["object_index"] = compact.get("object_index", [])[:250]
        compact["relevant_objects"] = compact.get("relevant_objects", [])[:16]
        compact["relevant_columns"] = compact.get("relevant_columns", [])[:1000]
        compact["modules"] = [
            {**row, "definition": str(row.get("definition", ""))[:2000]}
            for row in compact.get("modules", [])
        ]
        while True:
            serialized = json.dumps(compact, ensure_ascii=False, default=str)
            if len(serialized) <= max_chars:
                return serialized
            for key in ("relevant_columns", "modules", "relevant_objects", "object_index"):
                values = compact.get(key, [])
                if values:
                    compact[key] = values[:len(values) // 2] if len(values) > 1 else []
                    break
            else:
                return json.dumps({"context_truncated": True}, ensure_ascii=False)
