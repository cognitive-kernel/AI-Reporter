"""Reconcile fetched object rows with an independent SQL Server catalog count."""
from collections import Counter


def _key(schema, type_code):
    return (str(schema or "").casefold(), str(type_code or "UNKNOWN").casefold())


def reconcile_catalog_object_counts(objects, reference_counts):
    """Compare scanned sys.objects rows with independently fetched grouped counts."""
    scanned = Counter(
        _key(item.get("schema_name"), item.get("type"))
        for item in (objects or [])
    )
    reference = Counter()
    for item in reference_counts or []:
        key = _key(item.get("schema_name"), item.get("type"))
        try:
            count = int(item.get("object_count") or 0)
        except (TypeError, ValueError):
            count = 0
        reference[key] += count

    keys = sorted(set(scanned) | set(reference))
    differences = [
        {
            "schema": schema,
            "type": type_code,
            "scanned_count": scanned[(schema, type_code)],
            "catalog_count": reference[(schema, type_code)],
            "difference": scanned[(schema, type_code)] - reference[(schema, type_code)],
        }
        for schema, type_code in keys
        if scanned[(schema, type_code)] != reference[(schema, type_code)]
    ]
    return {
        "status": "matched" if not differences else "mismatch",
        "scanned_object_count": sum(scanned.values()),
        "catalog_object_count": sum(reference.values()),
        "matched_type_schema_groups": len(keys) - len(differences),
        "mismatch_group_count": len(differences),
        "differences": differences,
        "method": "sys.objects grouped independently by schema_id and type, compared with fetched object rows",
        "limitations": [
            "Both counts use the connected principal's SQL Server metadata visibility; this does not prove visibility of objects hidden by permissions.",
            "The comparison covers schema-scoped objects exposed by sys.objects, not server-level objects or SQL Agent metadata.",
        ],
    }
