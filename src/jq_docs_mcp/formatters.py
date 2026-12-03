"""Progressive, token-conscious Markdown formatters for jq-docs-mcp."""

from __future__ import annotations

import re
from collections.abc import Iterable

from .search import SearchHit


def _get(obj, key: str, default=""):
    if obj is None:
        return default
    if isinstance(obj, dict):
        value = obj.get(key, default)
    else:
        try:
            value = obj[key]
        except (IndexError, KeyError, TypeError):
            value = getattr(obj, key, default)
    return default if value is None else value


def _one_line(text: object, max_len: int = 110) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    return value if len(value) <= max_len else value[: max_len - 1].rstrip() + "…"


def _md_cell(text: object, max_len: int = 90) -> str:
    return _one_line(text, max_len).replace("|", "\\|") or "-"


def _source_url(obj) -> str:
    url = str(_get(obj, "source_url", "") or "")
    anchor = str(_get(obj, "anchor", "") or "")
    if anchor:
        anchor_part = anchor[1:] if anchor.startswith("#") else anchor
        if not url.endswith(f"#{anchor_part}"):
            url = f"{url}#{anchor_part}"
    return url


def _next_step(hit: SearchHit) -> str:
    if hit.entity_type == "function" and hit.doc_id:
        display = hit.title or hit.doc_id
        return f"`get_function_doc(\"{display}\")`"
    if hit.entity_type == "object" and hit.object_name:
        return f"`get_function_doc(\"{hit.object_name}\")`"
    if hit.entity_type == "table" and hit.table_name:
        return f"`get_table_schema(\"{hit.table_name}\")`"
    if hit.entity_type == "column" and hit.table_name:
        if hit.column_name:
            return f"`get_table_schema(\"{hit.table_name}\", column_filter=\"{hit.column_name}\")`"
        return f"`get_table_schema(\"{hit.table_name}\")`"
    return "`search_jq_docs(...)`"


def format_search_results(query: str, hits: list[SearchHit], exact_doc_markdown: str | None = None) -> str:
    """Format compact top-K search cards with progressive next-step hints."""
    parts: list[str] = []
    if exact_doc_markdown:
        parts.extend([exact_doc_markdown.rstrip(), "", "---", ""])
    if not hits:
        parts.append(f"## Search Results: `{query}`\n\nNo matching JoinQuant documentation entity found.")
        parts.append("Try `list_catalog(\"tables\")`, or search a shorter function/table/field keyword.")
        return "\n".join(parts)

    parts.append(f"## Search Results: `{query}` — top {len(hits)}")
    for index, hit in enumerate(hits, start=1):
        badge = f" ⚠️ 含未来函数/避坑提示({hit.warning_count})" if hit.warning_count > 0 else ""
        type_label = hit.entity_type
        subtitle = _one_line(hit.subtitle or "-", 80)
        parts.append(f"{index}. **{hit.title}** `{type_label}` — {subtitle}{badge}")
        signature = _one_line(hit.signature or type_label, 68)
        parts.append(f"   `{signature}` · `{hit.entity_id}` → {_next_step(hit)}")
    parts.append("Resources: `jq://function/{name}` · `jq://table/{table_name}`")
    return "\n".join(parts)


def format_function_doc(doc, params: Iterable, warnings: Iterable, include_examples: bool = False, compact: bool = False) -> str:
    """Format one function document, omitting example code unless requested."""
    namespace = _get(doc, "namespace", "core")
    name = _get(doc, "function_name") if namespace in {"core", "jqdata"} else (_get(doc, "id") or _get(doc, "function_name"))
    lines = [f"# Function: `{name}`"]
    if _get(doc, "chinese_name"):
        lines.append(f"**Chinese Name:** {_get(doc, 'chinese_name')}")
    if _get(doc, "namespace") and _get(doc, "namespace") != "core":
        lines.append(f"**Namespace:** `{_get(doc, 'namespace')}`")
    lines.append(f"**Section:** {_get(doc, 'section', '-')}")
    if _get(doc, "call_signature"):
        lines.extend(["", "## Signature", f"`{_get(doc, 'call_signature')}`"])
    if _get(doc, "description"):
        description = str(_get(doc, "description")).strip()
        if compact:
            description = _one_line(description, 260)
        lines.extend(["", "## Description", description])

    params = list(params or [])
    lines.extend(["", "## Parameters"])
    if params:
        lines.append("| Name | Type | Required | Default | Description |")
        lines.append("|---|---|---|---|---|")
        for param in params:
            required = "Yes" if int(_get(param, "is_required", 1) or 0) else "No"
            lines.append(
                "| {name} | {ptype} | {req} | {default} | {desc} |".format(
                    name=_md_cell(_get(param, "param_name"), 40),
                    ptype=_md_cell(_get(param, "param_type"), 35),
                    req=required,
                    default=_md_cell(_get(param, "default_value"), 120),
                    desc=_md_cell(_get(param, "description"), 70 if compact else 120),
                )
            )
    else:
        lines.append("_No documented parameters._")

    warnings = list(warnings or [])
    unique_warnings = []
    seen_warnings = set()
    for warning in warnings:
        content = str(_get(warning, "content", "")).strip()
        marker = re.sub(r"\s+", "", content)[:180]
        if content and marker not in seen_warnings:
            seen_warnings.add(marker)
            unique_warnings.append(warning)
    omitted_warning_count = max(0, len(unique_warnings) - 5) if compact else 0
    if compact:
        unique_warnings = unique_warnings[:5]
    lines.extend(["", "## ⚠️ 注意 / 避坑"])
    if unique_warnings:
        for warning in unique_warnings:
            category = _get(warning, "category", "general") or "general"
            content = str(_get(warning, "content", "")).strip()
            if compact:
                content = _one_line(content, 180)
            if content:
                lines.append(f"- **{category}** — {content}")
        if omitted_warning_count:
            lines.append(f"- … 另有 {omitted_warning_count} 条提示；用 `get_function_doc` 展开查看。")
    else:
        lines.append("_暂无特殊风险提示；仍请以聚宽官方文档和回测结果为准。_")

    if _get(doc, "return_type"):
        lines.extend(["", "## Return Type", f"`{_get(doc, 'return_type')}`"])
    if include_examples and _get(doc, "example_code"):
        lines.extend(["", "## Example", "```python", str(_get(doc, "example_code")).strip(), "```"])
    source = _source_url(doc)
    if source:
        lines.extend(["", f"**Source:** {source}"])
    return "\n".join(lines)


def format_object_doc(obj, attrs: Iterable) -> str:
    """Format one strategy object document (Context, Portfolio, Position, Order, ...)."""
    name = _get(obj, "object_name")
    lines = [f"# Object: `{name}`"]
    if _get(obj, "chinese_name"):
        lines.append(f"**Chinese Name:** {_get(obj, 'chinese_name')}")
    lines.append(f"**Section:** {_get(obj, 'section', '-')}")
    if _get(obj, "description"):
        lines.extend(["", "## Description", str(_get(obj, "description")).strip()])
    attrs = list(attrs or [])
    lines.extend(["", "## Attributes"])
    if attrs:
        lines.append("| Name | Type | Description |")
        lines.append("|---|---|---|")
        for attr in attrs:
            lines.append(
                f"| {_md_cell(_get(attr, 'attr_name'), 45)} | {_md_cell(_get(attr, 'attr_type'), 40)} | "
                f"{_md_cell(_get(attr, 'description'), 130)} |"
            )
    else:
        lines.append("_No documented attributes._")
    source = _source_url(obj)
    if source:
        lines.extend(["", f"**Source:** {source}"])
    return "\n".join(lines)


def format_table_schema(table, columns: Iterable, total_count: int, limit: int, offset: int, column_filter: str | None = None) -> str:
    """Format a compact, paginated table schema."""
    columns = list(columns or [])
    name = _get(table, "table_name")
    title = f"# Table: `{name}`"
    chinese_name = str(_get(table, "chinese_name", "") or "")
    if chinese_name and chinese_name != str(name) and not chinese_name.startswith(f"{name} "):
        title += f" — {chinese_name}"
    lines = [title]
    lines.append(f"**Module:** `{_get(table, 'module', 'general')}`")
    if _get(table, "description"):
        lines.append(f"**Description:** {_one_line(_get(table, 'description'), 180)}")
    shown_from = offset + 1 if columns else 0
    shown_to = offset + len(columns)
    filter_note = f" matching `{column_filter}`" if column_filter else ""
    lines.append(f"**Columns:** showing {shown_from}–{shown_to} of {total_count}{filter_note}")
    if _get(table, "query_example"):
        lines.extend(["", "## Query Example", "```python", str(_get(table, "query_example")).strip(), "```"])

    lines.extend(["", "| Column | Type | Meaning | Description |", "|---|---|---|---|"])
    if columns:
        for column in columns:
            lines.append(
                f"| {_md_cell(_get(column, 'column_name'), 48)} | {_md_cell(_get(column, 'column_type'), 28)} | "
                f"{_md_cell(_get(column, 'meaning'), 65)} | {_md_cell(_get(column, 'description'), 90)} |"
            )
    else:
        lines.append("| - | - | - | No columns in this page/filter |")

    if total_count > offset + len(columns):
        next_offset = offset + len(columns)
        args = [f'"{name}"']
        if column_filter:
            args.append(f'column_filter="{column_filter}"')
        args.extend([f"limit={limit}", f"offset={next_offset}"])
        lines.extend(["", f"> More columns available: `get_table_schema({', '.join(args)})`"])
    elif column_filter:
        lines.extend(["", f"> Filtered view. Clear `column_filter` or use `jq://table/{name}` for the full schema."])
    source = _source_url(table)
    if source:
        lines.extend(["", f"**Source:** {source}"])
    return "\n".join(lines)


def format_catalog(scope: str, items: Iterable[dict], total_count: int) -> str:
    """Format a compact catalog of sections, tables, or strategy objects."""
    items = list(items or [])
    lines = [f"# Catalog: `{scope}` — showing {len(items)} of {total_count}"]
    if not items:
        lines.append("_No entries found._")
        return "\n".join(lines)
    for item in items:
        if scope == "sections":
            lines.append(
                f"- **{item.get('section', '-')}** — {item.get('function_count', 0)} functions, "
                f"{item.get('object_count', 0)} objects, {item.get('table_count', 0)} tables"
            )
        elif scope == "tables":
            label = item.get("table_name", "-")
            cn = f" — {item.get('chinese_name')}" if item.get("chinese_name") else ""
            lines.append(
                f"- `{label}`{cn} · module `{item.get('module', 'general')}` · {item.get('column_count', 0)} columns"
            )
        else:
            label = item.get("object_name", "-")
            cn = f" — {item.get('chinese_name')}" if item.get("chinese_name") else ""
            lines.append(f"- `{label}`{cn} · {item.get('attr_count', 0)} attributes")
    if total_count > len(items):
        lines.append(f"\nUse `list_catalog(\"{scope}\", limit={min(total_count, len(items) * 2)})` for more.")
    return "\n".join(lines)
