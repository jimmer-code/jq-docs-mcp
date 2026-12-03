from __future__ import annotations

import keyword
import re
import sqlite3
from pathlib import Path

import pytest

from jq_docs_mcp.db import DEFAULT_DB_PATH
from jq_docs_mcp.scraper.audit_db import audit

ASCII_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@pytest.fixture()
def conn():
    if not DEFAULT_DB_PATH.exists():
        pytest.skip("production DB has not been built yet")
    db = sqlite3.connect(f"file:{DEFAULT_DB_PATH}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


def test_audit_gate_passes() -> None:
    ok, lines = audit(DEFAULT_DB_PATH)
    assert ok, "\n".join(lines)


def test_integrity_meta_and_counts(conn) -> None:
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM meta")}
    assert meta["schema_version"] == "2.0"
    assert meta["source_pages_count"] == "20"
    assert int(meta["func_count"]) > 400
    assert int(meta["table_count"]) > 150
    assert int(meta["column_count"]) > 4000
    assert int(meta["warning_count"]) > 50


def test_no_invalid_functions_or_prose_params(conn) -> None:
    for row in conn.execute("SELECT function_name FROM api_docs"):
        assert ASCII_IDENT_RE.fullmatch(row["function_name"])
        assert not keyword.iskeyword(row["function_name"])
        assert row["function_name"] not in {"definitialize", "classOrderStatus", "limit", "print"}
        assert not re.match(r"^(STK|MAC)_", row["function_name"])
    for row in conn.execute("SELECT DISTINCT param_name FROM api_params"):
        assert ASCII_IDENT_RE.fullmatch(row["param_name"])
        assert len(row["param_name"]) <= 40


def test_required_functions_objects_tables(conn) -> None:
    funcs = {r["function_name"] for r in conn.execute("SELECT function_name FROM api_docs")}
    assert {
        "initialize", "before_trading_start", "handle_data", "after_trading_end", "process_initialize",
        "after_code_changed", "on_strategy_end", "on_event", "run_daily", "run_weekly", "run_monthly",
        "unschedule_all", "order", "order_target", "order_value", "order_target_value", "set_order_cost",
        "set_slippage", "set_option", "set_benchmark", "get_price", "get_bars", "get_fundamentals",
        "get_current_data", "get_billboard_list", "get_money_flow", "get_mtss", "get_industry_stocks",
        "get_index_weights", "get_all_securities", "get_trade_days", "history", "attribute_history",
    } <= funcs

    objs = {r["object_name"] for r in conn.execute("SELECT object_name FROM api_objects")}
    assert {"Context", "Portfolio", "SubPortfolio", "Position", "Order", "Trade", "SecurityUnitData", "OrderStatus"} <= objs

    tables = {r["table_name"] for r in conn.execute("SELECT table_name FROM doc_tables")}
    assert {
        "valuation", "balance", "income", "cash_flow", "indicator", "STK_SHAREHOLDER_TOP10", "STK_XR_XD",
        "STK_ML_QUOTA", "STK_LIMITED_SHARES_UNLIMIT", "CCTV_NEWS",
    } <= tables


def test_param_defaults_examples_warnings_and_traceability(conn) -> None:
    row = conn.execute("SELECT * FROM api_docs WHERE id='core.run_daily'").fetchone()
    assert row is not None
    assert row["example_code"] and "\n" in row["example_code"]
    assert row["source_url"].endswith("?name=api")
    assert row["anchor"]
    params = {r["param_name"]: r for r in conn.execute("SELECT * FROM api_params WHERE doc_id='core.run_daily'")}
    assert params["time"]["default_value"] == "'9:30'"
    assert params["time"]["is_required"] == 0
    warning_count = conn.execute("SELECT COUNT(*) FROM api_warnings").fetchone()[0]
    assert warning_count > 50
    missing_trace = conn.execute(
        "SELECT COUNT(*) FROM api_docs WHERE source_url NOT LIKE 'https://www.joinquant.com/help/api/help?name=%' OR anchor IS NULL OR anchor=''"
    ).fetchone()[0]
    assert missing_trace == 0


def test_alpha_namespace_and_fts_completeness(conn) -> None:
    a101 = conn.execute("SELECT COUNT(*) FROM api_docs WHERE namespace='alpha101'").fetchone()[0]
    a191 = conn.execute("SELECT COUNT(*) FROM api_docs WHERE namespace='alpha191'").fetchone()[0]
    assert a101 >= 50 and a191 >= 150
    assert conn.execute(
        "SELECT COUNT(*) FROM api_docs WHERE namespace NOT IN ('alpha101','alpha191') AND function_name GLOB 'alpha_[0-9][0-9][0-9]'"
    ).fetchone()[0] == 0

    fts = conn.execute("SELECT COUNT(*) FROM fts_entities").fetchone()[0]
    expected = sum(
        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("api_docs", "api_objects", "doc_tables", "table_columns")
    )
    assert fts == expected
    assert conn.execute("SELECT COUNT(*) FROM fts_entities WHERE entity_id='func:core.get_price'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM fts_entities WHERE entity_id='table:valuation'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM fts_entities WHERE entity_type='column'").fetchone()[0] > 4000
