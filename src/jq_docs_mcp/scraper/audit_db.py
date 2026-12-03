"""Quality-gate auditor for the generated JoinQuant knowledge database."""

from __future__ import annotations

import argparse
import keyword
import re
import sqlite3
import sys
from pathlib import Path

from jq_docs_mcp.db import DEFAULT_DB_PATH

ASCII_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
LEGACY_ARTIFACTS = {
    "definitialize",
    "defhandle_data",
    "defon_strategy_end",
    "classOrderStatus",
    "classMarketOrderStyle",
    "classMA5",
    "classROATTM",
}
BAD_NAMES = {"api", "auth", "print", "filter", "head", "info", "jqlib", "limit", "calc"}

CORE_FUNCTIONS = [
    "initialize",
    "before_trading_start",
    "handle_data",
    "after_trading_end",
    "process_initialize",
    "after_code_changed",
    "on_strategy_end",
    "on_event",
    "run_daily",
    "run_weekly",
    "run_monthly",
    "unschedule_all",
    "order",
    "order_target",
    "order_value",
    "order_target_value",
    "set_order_cost",
    "set_slippage",
    "set_option",
    "set_benchmark",
    "get_price",
    "get_bars",
    "get_fundamentals",
    "get_current_data",
    "get_billboard_list",
    "get_money_flow",
    "get_mtss",
    "get_industry_stocks",
    "get_index_weights",
    "get_all_securities",
    "get_trade_days",
    "history",
    "attribute_history",
]
CORE_OBJECTS = ["Context", "Portfolio", "SubPortfolio", "Position", "Order", "Trade", "SecurityUnitData", "OrderStatus"]
CORE_TABLES = [
    "valuation",
    "balance",
    "income",
    "cash_flow",
    "indicator",
    "STK_SHAREHOLDER_TOP10",
    "STK_XR_XD",
    "STK_ML_QUOTA",
    "STK_LIMITED_SHARES_UNLIMIT",
]


def _one(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> int:
    return int(conn.execute(sql, args).fetchone()[0])


def audit(db_path: str | Path = DEFAULT_DB_PATH) -> tuple[bool, list[str]]:
    path = Path(db_path)
    lines: list[str] = []
    failures: list[str] = []

    def check(ok: bool, label: str, detail: str) -> None:
        lines.append(f"{'PASS' if ok else 'FAIL'}  {label:42s} {detail}")
        if not ok:
            failures.append(f"{label}: {detail}")

    if not path.exists():
        return False, [f"FAIL  db exists                                   missing: {path}"]
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        check(integrity == "ok", "sqlite integrity_check", integrity)

        counts = {
            name: _one(conn, f"SELECT COUNT(*) FROM {name}")
            for name in ("api_docs", "api_params", "api_warnings", "api_objects", "api_object_attrs", "doc_tables", "table_columns", "fts_entities")
        }
        lines.append(
            "INFO  counts                                     "
            + " ".join(f"{k}={v}" for k, v in counts.items())
            + f" bytes={path.stat().st_size}"
        )

        bad_functions = [
            row["function_name"]
            for row in conn.execute("SELECT function_name FROM api_docs")
            if not ASCII_IDENT_RE.fullmatch(row["function_name"])
            or keyword.iskeyword(row["function_name"])
            or row["function_name"] in LEGACY_ARTIFACTS
            or row["function_name"] in BAD_NAMES
            or row["function_name"].startswith("_")
            or re.match(r"^(?:STK|FUT|FUND|OPT|BOND|CONBOND|REPO|FINANCE|CCTV|SW[123]?|MAC)_", row["function_name"])
        ]
        check(not bad_functions, "zero invalid function_name", f"bad={len(bad_functions)} {bad_functions[:8]}")

        prose_params = [
            row["param_name"]
            for row in conn.execute("SELECT DISTINCT param_name FROM api_params")
            if not ASCII_IDENT_RE.fullmatch(row["param_name"])
            or len(row["param_name"]) > 40
            or keyword.iskeyword(row["param_name"])
            or row["param_name"].lower() in {"none", "true", "false"}
        ]
        check(not prose_params, "zero prose param_name", f"bad={len(prose_params)} {prose_params[:8]}")

        # A legitimate macro table may use a column named ``content`` (for
        # example the statistics-release calendar).  The legacy defect is the
        # exact CCTV shape where a MAC_* table simultaneously has day/title/
        # content as its copied schema.
        fabricated_mac_tables = _one(
            conn,
            """SELECT COUNT(*) FROM (
                 SELECT table_name FROM table_columns
                 WHERE table_name LIKE 'MAC\\_%' ESCAPE '\\' AND column_name IN ('day','title','content')
                 GROUP BY table_name HAVING COUNT(DISTINCT column_name)=3
               )""",
        )
        check(fabricated_mac_tables == 0, "zero fabricated MAC day/title/content", f"tables={fabricated_mac_tables}")

        present_funcs = {row["function_name"] for row in conn.execute("SELECT function_name FROM api_docs")}
        missing_funcs = [name for name in CORE_FUNCTIONS if name not in present_funcs]
        check(not missing_funcs, "core lifecycle/query functions present", f"missing={missing_funcs}")

        present_objects = {row["object_name"] for row in conn.execute("SELECT object_name FROM api_objects")}
        missing_objects = [name for name in CORE_OBJECTS if name not in present_objects]
        check(not missing_objects, "core strategy objects present", f"missing={missing_objects}")

        present_tables = {row["table_name"] for row in conn.execute("SELECT table_name FROM doc_tables")}
        missing_tables = [name for name in CORE_TABLES if name not in present_tables]
        check(not missing_tables, "core data tables present", f"missing={missing_tables}")

        check(counts["api_warnings"] > 50, "warnings > 50", f"warnings={counts['api_warnings']}")

        alpha101 = conn.execute("SELECT id,function_name FROM api_docs WHERE namespace='alpha101'").fetchall()
        alpha191 = conn.execute("SELECT id,function_name FROM api_docs WHERE namespace='alpha191'").fetchall()
        a101_clean = len(alpha101) >= 50 and all(r["id"].startswith("alpha101.") and re.fullmatch(r"alpha_\d{3}", r["function_name"]) for r in alpha101)
        a191_clean = len(alpha191) >= 150 and all(r["id"].startswith("alpha191.") and re.fullmatch(r"alpha_\d{3}", r["function_name"]) for r in alpha191)
        collisions = _one(
            conn,
            """SELECT COUNT(*) FROM (
                 SELECT function_name FROM api_docs
                 WHERE namespace IN ('alpha101','alpha191') GROUP BY function_name HAVING COUNT(*)>1
               )""",
        )
        # The same alpha_NNN name must exist once in each namespace; a collision
        # means it was collapsed into an unprefixed/shared row.
        unprefixed_alpha = _one(conn, "SELECT COUNT(*) FROM api_docs WHERE namespace NOT IN ('alpha101','alpha191') AND function_name GLOB 'alpha_[0-9][0-9][0-9]'")
        check(a101_clean and a191_clean and unprefixed_alpha == 0, "alpha101/alpha191 namespaced cleanly", f"alpha101={len(alpha101)} alpha191={len(alpha191)} unprefixed={unprefixed_alpha}")

        technical_count = _one(conn, "SELECT COUNT(*) FROM api_docs WHERE namespace='technical_analysis'")
        check(technical_count > 80, "technical indicators > 80", f"count={technical_count}")

        total_entities = counts["api_docs"] + counts["api_objects"] + counts["doc_tables"] + counts["table_columns"]
        check(counts["fts_entities"] == total_entities, "FTS row count matches entities", f"fts={counts['fts_entities']} expected={total_entities}")

        meta = {row["key"]: row["value"] for row in conn.execute("SELECT key,value FROM meta")}
        required_meta = {"schema_version", "built_at", "source_pages", "source_pages_count", "func_count", "param_count", "warning_count", "object_count", "table_count", "column_count", "content_sha256"}
        missing_meta = sorted(required_meta - set(meta))
        check(not missing_meta and meta.get("source_pages_count") == "20", "meta table complete", f"missing={missing_meta} source_pages_count={meta.get('source_pages_count')}")
    finally:
        conn.close()
    return not failures, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    args = parser.parse_args(argv)
    ok, lines = audit(args.db_path)
    print("\n".join(lines))
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
