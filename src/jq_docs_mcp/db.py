"""SQLite schema, connection management, and CJK bigram helpers for jq-docs-mcp."""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

SCHEMA_VERSION = "2.0"

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "jq_knowledge.db"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_docs (
    id              TEXT PRIMARY KEY,
    function_name   TEXT NOT NULL,
    namespace       TEXT NOT NULL DEFAULT 'core',
    chinese_name    TEXT,
    section         TEXT NOT NULL,
    page_name       TEXT NOT NULL,
    call_signature  TEXT,
    description     TEXT,
    return_type     TEXT,
    example_code    TEXT,
    source_url      TEXT NOT NULL,
    anchor          TEXT,
    scraped_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_params (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id          TEXT NOT NULL REFERENCES api_docs(id) ON DELETE CASCADE,
    param_name      TEXT NOT NULL,
    param_type      TEXT,
    default_value   TEXT,
    is_required     INTEGER NOT NULL DEFAULT 1,
    description     TEXT,
    position        INTEGER NOT NULL DEFAULT 0,
    UNIQUE(doc_id, param_name)
);

CREATE TABLE IF NOT EXISTS api_warnings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id          TEXT NOT NULL REFERENCES api_docs(id) ON DELETE CASCADE,
    category        TEXT NOT NULL DEFAULT 'general',
    content         TEXT NOT NULL,
    UNIQUE(doc_id, content)
);

CREATE TABLE IF NOT EXISTS api_objects (
    object_name     TEXT PRIMARY KEY,
    chinese_name    TEXT,
    section         TEXT NOT NULL,
    description     TEXT,
    source_url      TEXT NOT NULL,
    anchor          TEXT
);

CREATE TABLE IF NOT EXISTS api_object_attrs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    object_name     TEXT NOT NULL REFERENCES api_objects(object_name) ON DELETE CASCADE,
    attr_name       TEXT NOT NULL,
    attr_type       TEXT,
    description     TEXT,
    UNIQUE(object_name, attr_name)
);

CREATE TABLE IF NOT EXISTS doc_tables (
    table_name      TEXT PRIMARY KEY,
    module          TEXT NOT NULL DEFAULT 'general',
    chinese_name    TEXT,
    section         TEXT NOT NULL,
    description     TEXT,
    query_example   TEXT,
    source_url      TEXT NOT NULL,
    anchor          TEXT,
    column_count    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS table_columns (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name      TEXT NOT NULL REFERENCES doc_tables(table_name) ON DELETE CASCADE,
    column_name     TEXT NOT NULL,
    column_type     TEXT,
    meaning         TEXT,
    description     TEXT,
    UNIQUE(table_name, column_name)
);

CREATE VIRTUAL TABLE IF NOT EXISTS fts_entities USING fts5(
    entity_id UNINDEXED,
    entity_type UNINDEXED,
    title,
    keywords,
    body,
    cjk_bigrams,
    tokenize = "unicode61 tokenchars '_.'"
);

CREATE INDEX IF NOT EXISTS idx_api_docs_name ON api_docs(function_name);
CREATE INDEX IF NOT EXISTS idx_api_docs_section ON api_docs(section);
CREATE INDEX IF NOT EXISTS idx_api_docs_namespace ON api_docs(namespace);
CREATE INDEX IF NOT EXISTS idx_api_params_doc ON api_params(doc_id);
CREATE INDEX IF NOT EXISTS idx_api_warnings_doc ON api_warnings(doc_id);
CREATE INDEX IF NOT EXISTS idx_api_warnings_cat ON api_warnings(category);
CREATE INDEX IF NOT EXISTS idx_api_object_attrs_obj ON api_object_attrs(object_name);
CREATE INDEX IF NOT EXISTS idx_doc_tables_module ON doc_tables(module);
CREATE INDEX IF NOT EXISTS idx_table_columns_table ON table_columns(table_name);
CREATE INDEX IF NOT EXISTS idx_table_columns_name ON table_columns(column_name);
"""


def extract_cjk_bigrams(text: str) -> str:
    """Expand CJK runs into space-separated character bigrams (and singletons for 1-char runs)."""
    if not text:
        return ""
    tokens: list[str] = []
    for run in _CJK_RE.findall(text):
        n = len(run)
        if n == 1:
            tokens.append(run)
        else:
            for i in range(n - 1):
                tokens.append(run[i : i + 2])
    return " ".join(tokens)


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve DB path from explicit arg, JQ_DB_PATH env var, or bundled data DB."""
    if db_path is not None:
        return Path(db_path)
    env_path = os.environ.get("JQ_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def init_db(db_path_or_conn: str | Path | sqlite3.Connection) -> sqlite3.Connection:
    """Initialize a writable SQLite database with the v2 schema."""
    if isinstance(db_path_or_conn, sqlite3.Connection):
        conn = db_path_or_conn
    else:
        path = Path(db_path_or_conn)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    return conn


def open_readonly_db(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open the SQLite knowledge base in read-only mode."""
    path = resolve_db_path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"JoinQuant knowledge DB not found at {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def get_meta(conn: sqlite3.Connection) -> dict[str, str]:
    """Return all key-value metadata rows from the meta table."""
    rows = conn.execute("SELECT key, value FROM meta ORDER BY key").fetchall()
    return {r["key"]: r["value"] for r in rows}
