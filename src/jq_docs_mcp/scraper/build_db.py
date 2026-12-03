"""Build the production FTS5 JoinQuant knowledge database."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import jq_docs_mcp.db as jq_db
from jq_docs_mcp.db import DEFAULT_DB_PATH, SCHEMA_VERSION, extract_cjk_bigrams, init_db

from .fetch import fetch_pages
from .pages import PAGE_SPECS
from .parser import parse_page


def default_cache_dir() -> Path:
    # In the v2 worktree the raw cache intentionally lives outside the repo so
    # large upstream payloads are never committed.
    return Path(__file__).resolve().parents[4] / "exp" / "raw_20"


def _init_schema_compatible(path: Path) -> sqlite3.Connection:
    """Initialize through db.init_db with SQLite's required FTS5 quoting.

    The read-only schema contract spells tokenchars without quoting it.  SQLite
    accepts that spelling on some older builds but 3.50 requires the tokenchar
    list to be a string literal inside the tokenizer directive.  This temporary
    in-memory normalization preserves the exact intended tokenizer semantics
    while keeping db.py untouched.
    """
    original_schema = jq_db.SCHEMA_SQL
    if "unicode61 tokenchars _." in original_schema:
        jq_db.SCHEMA_SQL = original_schema.replace(
            "unicode61 tokenchars _.", "unicode61 tokenchars ''_.''"
        )
    try:
        return init_db(path)
    finally:
        jq_db.SCHEMA_SQL = original_schema


def _insert_functions(conn: sqlite3.Connection, functions, scraped_at: str) -> None:
    for doc in functions:
        conn.execute(
            """INSERT INTO api_docs
            (id,function_name,namespace,chinese_name,section,page_name,call_signature,
             description,return_type,example_code,source_url,anchor,scraped_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                doc.doc_id,
                doc.function_name,
                doc.namespace,
                doc.chinese_name or None,
                doc.section,
                doc.page_name,
                doc.call_signature,
                doc.description or None,
                doc.return_type,
                doc.example_code,
                doc.source_url,
                doc.anchor,
                scraped_at,
            ),
        )
        for param in doc.params:
            conn.execute(
                """INSERT INTO api_params
                (doc_id,param_name,param_type,default_value,is_required,description,position)
                VALUES (?,?,?,?,?,?,?)""",
                (
                    doc.doc_id,
                    param.param_name,
                    param.param_type,
                    param.default_value,
                    param.is_required,
                    param.description or None,
                    param.position,
                ),
            )
        for warning in doc.warnings:
            conn.execute(
                "INSERT OR IGNORE INTO api_warnings (doc_id,category,content) VALUES (?,?,?)",
                (doc.doc_id, warning.category, warning.content),
            )


def _insert_objects(conn: sqlite3.Connection, objects) -> None:
    for obj in objects:
        conn.execute(
            """INSERT INTO api_objects
            (object_name,chinese_name,section,description,source_url,anchor)
            VALUES (?,?,?,?,?,?)""",
            (obj.object_name, obj.chinese_name or None, obj.section, obj.description or None, obj.source_url, obj.anchor),
        )
        for attr in obj.attrs:
            conn.execute(
                """INSERT INTO api_object_attrs (object_name,attr_name,attr_type,description)
                VALUES (?,?,?,?)""",
                (obj.object_name, attr.attr_name, attr.attr_type, attr.description or None),
            )


def _insert_tables(conn: sqlite3.Connection, tables) -> None:
    for table in tables:
        conn.execute(
            """INSERT INTO doc_tables
            (table_name,module,chinese_name,section,description,query_example,source_url,anchor,column_count)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                table.table_name,
                table.module,
                table.chinese_name or None,
                table.section,
                table.description or None,
                table.query_example,
                table.source_url,
                table.anchor,
                len(table.columns),
            ),
        )
        for col in table.columns:
            conn.execute(
                """INSERT INTO table_columns (table_name,column_name,column_type,meaning,description)
                VALUES (?,?,?,?,?)""",
                (table.table_name, col.column_name, col.column_type, col.meaning or None, col.description or None),
            )


def _fts_row(entity_id: str, entity_type: str, title: str, keywords: str, body: str) -> tuple[str, str, str, str, str, str]:
    cjk_source = " ".join([title, keywords, body])
    return (entity_id, entity_type, title, keywords, body, extract_cjk_bigrams(cjk_source))


def _insert_fts(conn: sqlite3.Connection, functions, objects, tables) -> int:
    rows: list[tuple[str, str, str, str, str, str]] = []
    for doc in functions:
        params = " ".join(
            f"{p.param_name} {p.param_type or ''} {p.default_value or ''} {p.description}"
            for p in doc.params
        )
        warnings = " ".join(f"{w.category} {w.content}" for w in doc.warnings)
        body = "\n".join(
            part
            for part in (
                doc.description,
                doc.return_type or "",
                params,
                warnings,
                (doc.example_code or "")[:5000],
            )
            if part
        )
        keywords = " ".join(
            x for x in (doc.function_name, doc.doc_id, doc.namespace, doc.chinese_name, doc.section, doc.call_signature or "") if x
        )
        rows.append(_fts_row(f"func:{doc.doc_id}", "function", doc.function_name, keywords, body))

    for obj in objects:
        attrs = " ".join(f"{a.attr_name} {a.attr_type or ''} {a.description}" for a in obj.attrs)
        body = "\n".join(x for x in (obj.description, attrs) if x)
        keywords = " ".join(x for x in (obj.object_name, obj.chinese_name, obj.section) if x)
        rows.append(_fts_row(f"obj:{obj.object_name}", "object", obj.object_name, keywords, body))

    for table in tables:
        col_text = " ".join(f"{c.column_name} {c.column_type or ''} {c.meaning} {c.description}" for c in table.columns)
        body = "\n".join(x for x in (table.description or "", table.query_example or "", col_text) if x)
        keywords = " ".join(x for x in (table.table_name, table.module, table.chinese_name, table.section) if x)
        rows.append(_fts_row(f"table:{table.table_name}", "table", table.table_name, keywords, body))
        for col in table.columns:
            cbody = " ".join(
                x
                for x in (
                    col.column_name,
                    col.column_type or "",
                    col.meaning,
                    col.description,
                    table.table_name,
                    table.chinese_name,
                )
                if x
            )
            ckeywords = f"{table.table_name}.{col.column_name} {table.table_name} {col.column_name} {table.module}"
            rows.append(
                _fts_row(
                    f"col:{table.table_name}.{col.column_name}",
                    "column",
                    f"{table.table_name}.{col.column_name}",
                    ckeywords,
                    cbody,
                )
            )

    conn.executemany(
        "INSERT INTO fts_entities (entity_id,entity_type,title,keywords,body,cjk_bigrams) VALUES (?,?,?,?,?,?)",
        rows,
    )
    conn.execute("INSERT INTO fts_entities(fts_entities) VALUES('optimize')")
    return len(rows)


def build_database(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    cache_dir: str | Path | None = None,
    refresh: bool = False,
    pages: Iterable[str] | None = None,
) -> dict:
    """Fetch, parse, merge, and write a fresh production database."""
    cache = Path(cache_dir) if cache_dir is not None else default_cache_dir()
    page_names = tuple(pages) if pages is not None else None
    fetched = fetch_pages(page_names, cache_dir=cache, refresh=refresh)
    parsed = [parse_page(item.spec, item.content_html, item.tree) for item in fetched]
    # Import here to keep the public path explicit even if merge helpers move.
    from .parser import merge_parsed_pages as _merge

    functions, objects, tables = _merge(parsed)

    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = _init_schema_compatible(path)
    scraped_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    try:
        _insert_functions(conn, functions, scraped_at)
        _insert_objects(conn, objects)
        _insert_tables(conn, tables)
        fts_count = _insert_fts(conn, functions, objects, tables)

        content_sha = hashlib.sha256()
        for item in fetched:
            content_sha.update(item.spec.name.encode("utf-8"))
            content_sha.update(b"\0")
            content_sha.update(item.content_html.encode("utf-8"))
            content_sha.update(b"\0")
        counts = {
            "schema_version": SCHEMA_VERSION,
            "built_at": scraped_at,
            "source_pages": ",".join(item.spec.name for item in fetched),
            "source_pages_count": str(len(fetched)),
            "func_count": str(len(functions)),
            "param_count": str(sum(len(x.params) for x in functions)),
            "warning_count": str(sum(len(x.warnings) for x in functions)),
            "object_count": str(len(objects)),
            "table_count": str(len(tables)),
            "column_count": str(sum(len(x.columns) for x in tables)),
            "fts_count": str(fts_count),
            "content_sha256": content_sha.hexdigest(),
        }
        conn.executemany("INSERT INTO meta (key,value) VALUES (?,?)", counts.items())
        conn.commit()
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        conn.execute("VACUUM")
        conn.commit()
    finally:
        conn.close()

    return {
        "db_path": str(path),
        "db_bytes": path.stat().st_size,
        "schema_version": SCHEMA_VERSION,
        "built_at": scraped_at,
        "source_pages_count": len(fetched),
        "func_count": len(functions),
        "param_count": int(counts["param_count"]),
        "warning_count": int(counts["warning_count"]),
        "object_count": len(objects),
        "table_count": len(tables),
        "column_count": int(counts["column_count"]),
        "fts_count": fts_count,
        "integrity_check": integrity,
        "content_sha256": counts["content_sha256"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--refresh", action="store_true", help="re-fetch upstream instead of using cache")
    parser.add_argument("--pages", nargs="*", help="optional subset of page names")
    args = parser.parse_args(argv)
    stats = build_database(db_path=args.db_path, cache_dir=args.cache_dir, refresh=args.refresh, pages=args.pages)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
