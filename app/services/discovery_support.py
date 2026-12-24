"""Reusable evidence and schema-retrieval helpers for semantic discovery."""
# ruff: noqa: F401
import json
import re
import time
from datetime import date, datetime
from decimal import Decimal
from numbers import Number
from urllib.parse import urlparse

import sqlglot
from sqlglot import exp

from app.knowledge import SchemaRetriever
from app.analysis.data_profiler import DataProfiler
from app.analysis.opaque_catalog import OpaqueCatalog, OpaqueCatalogError
from app.llm import LLMProviderError
from app.services.errors import AssistantError


class DiscoverySupport:
    @staticmethod
    def _discovery_candidate_limit(profile):
        """Scale detailed semantic candidates with database size under a hard budget."""
        total = int(
            (profile or {}).get("total_table_count")
            or len((profile or {}).get("tables", []))
        )
        return min(32, max(12, 8 + max(0, total) // 50))

    @staticmethod
    def _rank_profile_tables(profile, question=None, limit=12):
        """Rank tables from database evidence, independently of question vocabulary."""
        links = (profile.get("data_relationships") or {}).get("relationships", [])
        link_counts, neighbors = {}, {}
        for link in links:
            source, target = link.get("from_table_id"), link.get("to_table_id")
            if source:
                link_counts[source] = link_counts.get(source, 0) + 1
            if target:
                link_counts[target] = link_counts.get(target, 0) + 1
            if source and target:
                neighbors.setdefault(source, set()).add(target)
                neighbors.setdefault(target, set()).add(source)

        date_types = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset"}
        numeric_types = {"tinyint", "smallint", "int", "bigint", "decimal", "numeric",
                         "money", "smallmoney", "float", "real"}
        text_types = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}
        # Business meaning is never ranked from schema, table, or column names.
        # Identifiers are retained only for catalog lookup and SQL construction.
        ranked, by_id = [], {}
        for table in (profile.get("tables", []) + profile.get("view_profiles", [])):
            table_id = table.get("table_id")
            if not table_id:
                continue
            by_id[table_id] = table
            columns = table.get("columns", [])
            date_count = sum(
                str(c.get("data_type") or "").casefold() in date_types
                or bool({"date", "date_like"} & set((c.get("sample_value_kinds") or {}).keys()))
                for c in columns
            )
            numeric_count = sum(
                str(c.get("data_type") or "").casefold() in numeric_types
                or bool({"numeric", "numeric_like"} & set((c.get("sample_value_kinds") or {}).keys()))
                for c in columns
            )
            text_count = sum(str(c.get("data_type") or "").casefold() in text_types for c in columns)
            high_cardinality = sum(
                (c.get("sample_distinct_ratio") or 0) >= 0.8
                and (c.get("sample_distinct_count") or 0) >= 3 for c in columns
            )
            populated = sum(int(c.get("sample_non_null_count") or 0) > 0 for c in columns)
            sampled_links = link_counts.get(table_id, 0)
            declared_links = int(table.get("relationship_count") or 0)
            evidence = {
                "date_columns": date_count, "numeric_columns": numeric_count,
                "text_columns": text_count, "high_cardinality_columns": high_cardinality,
                "populated_columns": populated, "sampled_relationships": sampled_links,
                "declared_relationships": declared_links,
                "sampled_rows": int(table.get("sampled_rows") or 0),
                "profiling_error": bool(table.get("profiling_error")),
            }
            score = (
                min(date_count, 4) * 3 + min(numeric_count, 8) * 3
                + min(text_count, 8) + min(high_cardinality, 5) * 2
                + min(populated, 12) + min(sampled_links, 8) * 4
                + min(declared_links, 8) * 3
                + min(int(table.get("sampled_rows") or 0), 8)
            )
            if table.get("profiling_error"):
                score = 0
            has_substantive_shape = bool(
                date_count or numeric_count or high_cardinality
                or sampled_links or declared_links
            )
            if score and has_substantive_shape:
                evidence["structural_score"] = score
                ranked.append((score, evidence, table))

        ranked.sort(key=lambda item: (
            item[0], item[2].get("relationship_count", 0),
            item[2].get("approximate_row_count") or 0,
            str(item[2].get("table_id") or ""),
        ), reverse=True)
        selected = ranked[:max(1, int(limit))]
        selected_ids = {item[2]["table_id"] for item in selected}
        for _, _, table in selected:
            selected_ids.update(neighbors.get(table["table_id"], set()))

        results = []
        for table_id in selected_ids:
            table = by_id.get(table_id)
            if table is None:
                continue
            evidence = next(
                (item[1] for item in ranked if item[2].get("table_id") == table_id),
                {"sampled_relationships": link_counts.get(table_id, 0),
                 "connected_to_selected_candidate": True},
            )
            results.append({
                **table, "retrieval_method": "structural_profile_and_relationship_graph",
                "retrieval_evidence": evidence, "columns": table.get("columns", [])[:25],
            })
        results.sort(key=lambda item: (
            item["retrieval_evidence"].get("structural_score", 0),
            item["retrieval_evidence"].get("sampled_relationships", 0),
            item["retrieval_evidence"].get("declared_relationships", 0),
            item.get("table_id", ""),
        ), reverse=True)
        return results

    @staticmethod
    def _name_blind_discovery_question(question, profile):
        """Remove catalog identifiers from discovery text before any model call.

        Qualified references are mapped to opaque table IDs. Unqualified names
        are mapped only when unique; ambiguous identifiers are redacted rather
        than arbitrarily associated with an object.
        """
        import re

        replacements = {}
        table_names = {}
        column_names = {}
        schema_names = set()

        for table in (profile or {}).get("tables", []):
            if not isinstance(table, dict):
                continue
            table_id = str(table.get("table_id") or "")
            schema = str(table.get("schema") or "")
            name = str(table.get("table") or "")
            if not table_id:
                continue
            if schema:
                schema_names.add(schema)
            if name:
                table_names.setdefault(name.casefold(), set()).add(table_id)
            if schema and name:
                qualified = f"{schema}.{name}"
                replacements[qualified.casefold()] = table_id
                replacements[f"[{schema}].[{name}]".casefold()] = table_id
                replacements[f"[{schema}].{name}".casefold()] = table_id
                replacements[f"{schema}.[{name}]".casefold()] = table_id

            for index, column in enumerate(table.get("columns") or [], start=1):
                if not isinstance(column, dict):
                    continue
                column_name = str(
                    column.get("column") or column.get("column_name") or ""
                )
                if column_name:
                    column_names.setdefault(column_name.casefold(), set()).add(
                        f"{table_id}:C{index:04d}"
                    )

        for name in set(table_names) | set(column_names):
            table_ids = table_names.get(name, set())
            column_ids = column_names.get(name, set())
            if table_ids and column_ids:
                replacements[name] = "[AMBIGUOUS_OBJECT_IDENTIFIER]"
            elif table_ids:
                replacements[name] = (
                    next(iter(table_ids)) if len(table_ids) == 1
                    else "[AMBIGUOUS_TABLE_IDENTIFIER]"
                )
            elif column_ids:
                replacements[name] = (
                    next(iter(column_ids)) if len(column_ids) == 1
                    else "[AMBIGUOUS_COLUMN_IDENTIFIER]"
                )
        for schema in schema_names:
            replacements.setdefault(schema.casefold(), "[SCHEMA_IDENTIFIER]")

        result = str(question or "")
        for identifier in sorted(replacements, key=len, reverse=True):
            target = replacements[identifier]
            pattern = re.compile(
                rf"(?<![\w]){re.escape(identifier)}(?![\w])",
                flags=re.IGNORECASE,
            )
            result = pattern.sub(lambda _match, value=target: value, result)
        return result

    @staticmethod
    def _ollama_endpoint_is_loopback(ollama):
        """Only send transient grouped lifecycle labels to a local Ollama endpoint."""
        provider = getattr(ollama, "provider", ollama)
        configured = getattr(provider, "providers", None)
        if configured and any(
            not DiscoverySupport._is_loopback_url(getattr(item, "base_url", ""))
            for item in configured
        ):
            return False
        return DiscoverySupport._is_loopback_url(getattr(ollama, "base_url", ""))
    
    @staticmethod
    def _is_loopback_url(base_url):
        try:
            hostname = (urlparse(str(base_url or "")).hostname or "").casefold()
        except ValueError:
            return False
        return hostname in {"localhost", "127.0.0.1", "::1"}

    @staticmethod
    def _model_safe_profile_candidates(candidates, allow_value_terms=False):
        """Keep data-derived category tokens local unless Ollama is loopback."""
        result = []
        for table in candidates or []:
            if not isinstance(table, dict):
                continue
            copied = dict(table)
            columns = []
            for column in table.get("columns", []):
                if not isinstance(column, dict):
                    continue
                item = dict(column)
                semantics = item.get("sample_value_semantics")
                if isinstance(semantics, dict):
                    semantics = dict(semantics)
                    if not allow_value_terms:
                        semantics.pop("observed_tokens", None)
                        semantics.pop("observed_token_frequencies", None)
                    item["sample_value_semantics"] = semantics
                columns.append(item)
            copied["columns"] = columns
            result.append(copied)
        return result

    @staticmethod
    def _format_live_data_search_result(search_result):
        """Present only live match evidence; never infer matches from object names."""
        matches = search_result.get("matches") or []
        complete = bool(search_result.get("complete"))
        terms = search_result.get("terms_used") or []
        lines = []
        for index, item in enumerate(matches, start=1):
            columns = ", ".join(
                f"[{column.get('column')}]"
                for column in item.get("matched_columns", [])
            )
            matched_terms = ", ".join(item.get("matched_terms") or [])
            lines.append(
                f"{index}. [{item.get('schema')}].[{item.get('table')}] — "
                f"ستون‌های دارای تطبیق: {columns} — اصطلاحات منطبق: {matched_terms}"
            )

        if matches:
            answer = "تطبیق واقعی در محتوای جدول‌ها و Viewهای دیتابیس پیدا شد:"
            answer += chr(10) + chr(10).join(lines)
        elif complete:
            answer = (
                "در محتوای ستون‌های متنیِ قابل جست‌وجو، برای اصطلاحات استخراج‌شده "
                "هیچ تطبیقی پیدا نشد."
            )
        else:
            answer = (
                "تا این مرحله تطبیق قطعی پیدا نشد؛ اسکن داده‌ها کامل نشده است و "
                "نمی‌توان نتیجه منفی قطعی اعلام کرد."
            )

        coverage = (
            f"پوشش اسکن: {search_result.get('scanned_table_count', 0)} از "
            f"{search_result.get('eligible_table_count', 0)} جدول دارای ستون متنی؛ "
            f"{search_result.get('failed_table_count', 0)} خطای اسکن."
        )
        answer += chr(10) + coverage
        if not complete:
            answer += chr(10) + "نتیجه ناقص است و نباید به‌عنوان نبود داده تلقی شود."
        return {
            "answer": answer,
            "sql": None,
            "data": {
                "source": "live_sql_server_data_value_search",
                "live_data_search": search_result,
                "search_terms": terms,
                "raw_values_disclosed": False,
            },
            "chart": None,
        }

    @staticmethod
    def _name_blind_discovery_projection(candidates, relationship_graph,
                                         indirect_paths, sampled_relationships):
        """Project database evidence to opaque IDs before it reaches the model.

        Object names, SQL fragments, prior labels and semantic role taxonomies
        are deliberately excluded. Data-derived profiles and relationship
        validation facts remain available.
        """
        projected_tables = []
        column_ids = {}
        for table in candidates or []:
            if not isinstance(table, dict):
                continue
            table_id = str(table.get("table_id") or "")
            if not table_id:
                continue
            projected_columns = []
            for index, column in enumerate(table.get("columns") or [], start=1):
                if not isinstance(column, dict):
                    continue
                column_id = f"{table_id}:C{index:04d}"
                original_name = str(column.get("column") or column.get("column_name") or "")
                if original_name:
                    column_ids[(table_id, original_name.casefold())] = column_id
                projected_columns.append({
                    "column_id": column_id,
                    **{
                        key: column[key] for key in (
                            "data_type", "is_nullable", "is_identity",
                            "sampled_rows", "sample_distinct_count",
                            "sample_distinct_ratio", "sample_null_count",
                            "sample_null_ratio", "sample_min", "sample_max",
                            "sample_value_kinds", "sample_value_semantics",
                            "sample_statistics", "sampled_value_patterns",
                        ) if key in column
                    },
                })
            projected_tables.append({
                "table_id": table_id,
                **{
                    key: table[key] for key in (
                        "column_count", "profiled_column_count", "sampled_rows",
                        "approximate_row_count", "relationship_count",
                        "profiling_error", "column_profile_truncated",
                    ) if key in table
                },
                "columns": projected_columns,
            })

        def opaque_edge(edge):
            if not isinstance(edge, dict):
                return None
            source_id = str(edge.get("from_table_id") or "")
            target_id = str(edge.get("to_table_id") or "")
            if not source_id or not target_id:
                return None
            source_column = (edge.get("from_table") or {}).get("column")
            target_column = (edge.get("to_table") or {}).get("column")
            return {
                "from_table_id": source_id,
                "to_table_id": target_id,
                "from_column_id": column_ids.get((source_id, str(source_column).casefold()))
                    if source_column is not None else None,
                "to_column_id": column_ids.get((target_id, str(target_column).casefold()))
                    if target_column is not None else None,
                **{
                    key: edge[key] for key in (
                        "direction", "evidence_type", "verified", "confidence",
                        "validation_status", "shared_distinct_value_count",
                        "smaller_sample_coverage", "larger_sample_coverage",
                    ) if key in edge
                },
            }

        projected_graph = [
            item for item in (opaque_edge(edge) for edge in relationship_graph or [])
            if item is not None
        ]
        projected_samples = [
            item for item in (opaque_edge(edge) for edge in sampled_relationships or [])
            if item is not None
        ]
        projected_paths = []
        for path in indirect_paths or []:
            if not isinstance(path, dict):
                continue
            projected_paths.append({
                key: path[key] for key in (
                    "table_ids", "hop_count", "evidence_type",
                    "evidence_types", "all_edges_verified",
                ) if key in path
            })
        return {
            "candidates": projected_tables,
            "relationship_graph": projected_graph,
            "indirect_relationship_paths": projected_paths,
            "sampled_value_relationships": projected_samples,
            "identity_mapping": {
                "table_ids": sorted({item["table_id"] for item in projected_tables}),
                "column_ids": sorted(column_ids.values()),
            },
        }



