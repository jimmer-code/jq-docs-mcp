"""FastMCP server exposing the JoinQuant documentation knowledge base."""

from __future__ import annotations

import os

os.environ.setdefault("FASTMCP_SHOW_SERVER_BANNER", "false")

import json
import threading
from pathlib import Path
from typing import Literal

from fastmcp import FastMCP

from . import __version__
from .db import get_meta, open_readonly_db
from .formatters import (
    format_catalog,
    format_function_doc,
    format_object_doc,
    format_search_results,
    format_table_schema,
)
from .glossary import resolve_table_alias
from .search import SearchEngine

READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

EntityType = Literal["all", "function", "table", "column", "object"]
CatalogScope = Literal["sections", "tables", "objects"]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def create_server(db_path: str | Path | None = None) -> FastMCP:
    """Create a configured FastMCP server for any SQLite knowledge DB path."""
    conn = open_readonly_db(db_path)
    lock = threading.RLock()
    engine = SearchEngine(conn)
    mcp = FastMCP(name="jq-docs-mcp", version=__version__)

    def _function_row(name: str, exact_only: bool = False):
        with lock:
            row = conn.execute("SELECT * FROM api_docs WHERE id = ?", (name,)).fetchone()
            if row:
                return row
            rows = conn.execute(
                "SELECT * FROM api_docs WHERE function_name = ? "
                "ORDER BY CASE namespace WHEN 'core' THEN 0 WHEN 'jqdata' THEN 1 WHEN 'stock' THEN 2 ELSE 3 END, id LIMIT 1",
                (name,),
            ).fetchall()
            if rows:
                return rows[0]
            if exact_only:
                return None
            row = conn.execute("SELECT * FROM api_docs WHERE lower(id) = lower(?)", (name,)).fetchone()
            if row:
                return row
            rows = conn.execute(
                "SELECT * FROM api_docs WHERE lower(function_name) = lower(?) "
                "ORDER BY CASE namespace WHEN 'core' THEN 0 WHEN 'jqdata' THEN 1 WHEN 'stock' THEN 2 ELSE 3 END, id LIMIT 1",
                (name,),
            ).fetchall()
            return rows[0] if rows else None

    def _object_row(name: str, exact_only: bool = False):
        with lock:
            row = conn.execute("SELECT * FROM api_objects WHERE object_name = ?", (name,)).fetchone()
            if row or exact_only:
                return row
            return conn.execute(
                "SELECT * FROM api_objects WHERE lower(object_name) = lower(?)", (name,)
            ).fetchone()

    def _function_markdown(
        name: str,
        include_examples: bool = False,
        compact: bool = False,
        exact_only: bool = False,
    ) -> str | None:
        with lock:
            doc = _function_row(name, exact_only=exact_only)
            if not doc:
                return None
            params = conn.execute(
                "SELECT * FROM api_params WHERE doc_id = ? ORDER BY position, id", (doc["id"],)
            ).fetchall()
            warnings = conn.execute(
                "SELECT * FROM api_warnings WHERE doc_id = ? ORDER BY id", (doc["id"],)
            ).fetchall()
            return format_function_doc(doc, params, warnings, include_examples=include_examples, compact=compact)

    def _object_markdown(name: str, exact_only: bool = False) -> str | None:
        with lock:
            obj = _object_row(name, exact_only=exact_only)
            if not obj:
                return None
            attrs = conn.execute(
                "SELECT * FROM api_object_attrs WHERE object_name = ? ORDER BY id", (obj["object_name"],)
            ).fetchall()
            return format_object_doc(obj, attrs)

    def _not_found_entity(name: str) -> str:
        suggestions = engine.suggest_functions(name, limit=5)
        lines = [f"# Not found: `{name}`", "", "No function or strategy object with that exact name exists."]
        if suggestions:
            lines.extend(["", "Did you mean:"])
            lines.extend(f"- `{item}`" for item in suggestions)
            lines.extend(["", f"Try `get_function_doc(\"{suggestions[0]}\")`."])
        lines.append("You can also use `search_jq_docs(...)` for natural-language lookup.")
        return "\n".join(lines)

    def _table_row(name: str):
        candidates = []
        raw = (name or "").strip()
        if raw:
            candidates.append(raw)
        alias = resolve_table_alias(raw)
        if alias and alias not in candidates:
            candidates.append(alias)
        with lock:
            for candidate in candidates:
                row = conn.execute("SELECT * FROM doc_tables WHERE table_name = ?", (candidate,)).fetchone()
                if row:
                    return row
                row = conn.execute(
                    "SELECT * FROM doc_tables WHERE lower(table_name) = lower(?)", (candidate,)
                ).fetchone()
                if row:
                    return row
        return None

    def _table_markdown(table_name: str, column_filter: str | None, limit: int, offset: int) -> str:
        table = _table_row(table_name)
        if not table:
            suggestions = engine.suggest_tables(table_name, limit=5)
            lines = [f"# Table not found: `{table_name}`"]
            if suggestions:
                lines.extend(["", "Did you mean:"])
                lines.extend(f"- `{item}`" for item in suggestions)
                lines.extend(["", f"Try `get_table_schema(\"{suggestions[0]}\")`."])
            lines.append("Use `list_catalog(\"tables\")` to inspect available tables.")
            return "\n".join(lines)

        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        real_name = table["table_name"]
        args: list[object] = [real_name]
        where = "table_name = ?"
        if column_filter:
            needle = f"%{_escape_like(column_filter)}%"
            where += (
                " AND (column_name LIKE ? ESCAPE '\\' OR meaning LIKE ? ESCAPE '\\'"
                " OR description LIKE ? ESCAPE '\\')"
            )
            args.extend([needle, needle, needle])
        with lock:
            total_count = conn.execute(
                f"SELECT COUNT(*) AS n FROM table_columns WHERE {where}", args
            ).fetchone()["n"]
            columns = conn.execute(
                f"SELECT * FROM table_columns WHERE {where} ORDER BY id LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
        return format_table_schema(table, columns, total_count, limit, offset, column_filter=column_filter)

    def search_jq_docs(
        query: str,
        entity_type: EntityType = "all",
        limit: int = 5,
    ) -> str:
        """Search JoinQuant functions, objects, tables, and table columns progressively."""
        requested = (entity_type or "all").lower()
        exact_name = (query or "").strip()
        if requested in {"all", "function", "object"} and exact_name:
            if requested in {"all", "function"}:
                markdown = _function_markdown(exact_name, include_examples=False, compact=True, exact_only=True)
                if markdown:
                    return markdown
            if requested in {"all", "object"}:
                markdown = _object_markdown(exact_name, exact_only=True)
                if markdown:
                    return markdown
            if requested in {"all", "function"}:
                markdown = _function_markdown(exact_name, include_examples=False, compact=True)
                if markdown:
                    return markdown
            if requested in {"all", "object"}:
                markdown = _object_markdown(exact_name)
                if markdown:
                    return markdown
        with lock:
            hits = engine.search(query, entity_type=entity_type, limit=limit)
        text = format_search_results(query, hits)
        if not hits:
            suggestions = engine.suggest_functions(query, limit=3)
            if suggestions:
                text += "\n\nClosest function/object names: " + ", ".join(f"`{s}`" for s in suggestions)
        return text

    def get_function_doc(name: str, include_examples: bool = False) -> str:
        """Return the full documentation for one function or strategy object."""
        for exact_only in (True, False):
            markdown = _function_markdown(name, include_examples=include_examples, exact_only=exact_only)
            if markdown:
                return markdown
            markdown = _object_markdown(name, exact_only=exact_only)
            if markdown:
                return markdown
        return _not_found_entity(name)

    def get_table_schema(
        table_name: str,
        column_filter: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> str:
        """Return a compact, paginated schema for one data table."""
        return _table_markdown(table_name, column_filter, limit, offset)

    def list_catalog(scope: CatalogScope = "sections", filter: str | None = None, limit: int = 40) -> str:
        """List documentation sections, data tables, or strategy objects."""
        scope_value = (scope or "sections").lower()
        limit = max(1, min(int(limit), 200))
        needle = (filter or "").strip().lower()
        with lock:
            if scope_value == "sections":
                rows = conn.execute(
                    "SELECT section, SUM(function_count) AS function_count, "
                    "SUM(object_count) AS object_count, SUM(table_count) AS table_count FROM ("
                    "SELECT section, 1 AS function_count, 0 AS object_count, 0 AS table_count FROM api_docs "
                    "UNION ALL SELECT section, 0, 1, 0 FROM api_objects "
                    "UNION ALL SELECT section, 0, 0, 1 FROM doc_tables"
                    ") GROUP BY section ORDER BY section"
                ).fetchall()
                items = [dict(row) for row in rows]
            elif scope_value == "tables":
                rows = conn.execute(
                    "SELECT table_name, module, chinese_name, column_count FROM doc_tables ORDER BY table_name"
                ).fetchall()
                items = [dict(row) for row in rows]
            elif scope_value == "objects":
                rows = conn.execute(
                    "SELECT o.object_name, o.chinese_name, COUNT(a.id) AS attr_count "
                    "FROM api_objects o LEFT JOIN api_object_attrs a ON a.object_name = o.object_name "
                    "GROUP BY o.object_name, o.chinese_name ORDER BY o.object_name"
                ).fetchall()
                items = [dict(row) for row in rows]
            else:
                raise ValueError("scope must be one of: sections, tables, objects")
        if needle:
            items = [
                item for item in items
                if needle in " ".join(str(value) for value in item.values()).lower()
            ]
        total_count = len(items)
        return format_catalog(scope_value, items[:limit], total_count)

    for fn, tool_name in [
        (search_jq_docs, "search_jq_docs"),
        (get_function_doc, "get_function_doc"),
        (get_table_schema, "get_table_schema"),
        (list_catalog, "list_catalog"),
    ]:
        mcp.tool(name=tool_name, annotations=READ_ONLY_ANNOTATIONS)(fn)

    def function_resource(name: str) -> str:
        return get_function_doc(name, include_examples=True)

    def table_resource(table_name: str) -> str:
        return _table_markdown(table_name, column_filter=None, limit=50, offset=0)

    def meta_resource() -> str:
        with lock:
            return json.dumps(get_meta(conn), ensure_ascii=False, indent=2, sort_keys=True)

    mcp.resource("jq://function/{name}", mime_type="text/markdown", name="function_doc")(function_resource)
    mcp.resource("jq://table/{table_name}", mime_type="text/markdown", name="table_schema")(table_resource)
    mcp.resource("jq://meta", mime_type="application/json", name="metadata")(meta_resource)
    return mcp
