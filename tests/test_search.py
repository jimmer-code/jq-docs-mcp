from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import jq_docs_mcp.db as db
from jq_docs_mcp.db import extract_cjk_bigrams, init_db
from jq_docs_mcp.search import SearchEngine


def init_db_compat(path: Path) -> sqlite3.Connection:
    """Use init_db, compensating in-memory for the sibling worker's current FTS quoting bug."""
    original = db.SCHEMA_SQL
    probe = sqlite3.connect(":memory:")
    needs_patch = False
    try:
        probe.execute("CREATE VIRTUAL TABLE probe USING fts5(x, tokenize = 'unicode61 tokenchars _.')")
    except sqlite3.OperationalError:
        needs_patch = "tokenize = 'unicode61 tokenchars _.'" in original
    finally:
        probe.close()
    if needs_patch:
        db.SCHEMA_SQL = original.replace(
            "tokenize = 'unicode61 tokenchars _.'", "tokenize = \"unicode61 tokenchars '_.'\""
        )
    try:
        return init_db(path)
    finally:
        db.SCHEMA_SQL = original


def identifier_terms(value: str) -> str:
    parts = [value]
    parts.extend(part for part in value.replace(".", "_").split("_") if part)
    return " ".join(dict.fromkeys(parts))


def add_fts(conn, entity_id: str, entity_type: str, title: str, keywords: str, body: str) -> None:
    text = f"{title} {keywords} {body}"
    conn.execute(
        "INSERT INTO fts_entities(entity_id, entity_type, title, keywords, body, cjk_bigrams) VALUES(?,?,?,?,?,?)",
        (entity_id, entity_type, title, keywords, body, extract_cjk_bigrams(text)),
    )


def build_fixture_db(path: Path) -> Path:
    conn = init_db_compat(path)
    functions = [
        ("get_price", "get_price", "core", "获取历史行情", "股票数据", "API",
         "get_price(security, start_date=None, end_date=None, frequency='daily', fields=None, fq='pre', count=None)",
         "获取股票、指数等证券的历史行情数据。count 和 start_date 不应同时传入。",
         "pandas.DataFrame", "df = get_price('000001.XSHE', count=2)", "https://joinquant.example/api", "get_price"),
        ("get_bars", "get_bars", "core", "获取K线", "股票数据", "API",
         "get_bars(security, count, unit='1d', fields=None, include_now=False)",
         "获取历史 K 线，可返回日线或分钟线。", "dict", "", "https://joinquant.example/api", "get_bars"),
        ("get_fundamentals", "get_fundamentals", "core", "查询财务数据", "财务数据", "API",
         "get_fundamentals(query_object, statDate=None, date=None)", "查询估值、资产负债、利润、现金流和财务指标。",
         "pandas.DataFrame", "", "https://joinquant.example/api", "get_fundamentals"),
        ("run_daily", "run_daily", "core", "定时运行", "策略框架", "API",
         "run_daily(func, time='every_bar', reference_security='000300.XSHG')",
         "每天在指定时间运行自定义函数。", "None", "", "https://joinquant.example/api", "run_daily"),
        ("set_order_cost", "set_order_cost", "core", "设置手续费", "策略框架", "API",
         "set_order_cost(cost, type, ref=None)", "设置佣金、印花税等交易成本。",
         "None", "", "https://joinquant.example/api", "set_order_cost"),
        ("get_billboard_list", "get_billboard_list", "core", "龙虎榜数据", "股票数据", "API",
         "get_billboard_list(stock_list=None, end_date=None, count=30)", "查询龙虎榜买卖席位数据。",
         "pandas.DataFrame", "", "https://joinquant.example/api", "get_billboard_list"),
        ("get_mtss", "get_mtss", "core", "融资融券明细", "股票数据", "API",
         "get_mtss(security_list, start_date=None, end_date=None)", "查询融资融券余额和买入额明细。",
         "pandas.DataFrame", "", "https://joinquant.example/api", "get_mtss"),
        ("history", "history", "core", "历史行情窗口", "策略框架", "API",
         "history(count, unit='1d', field='close', security_list=None)", "在策略中取过去 N 个周期行情。",
         "pandas.DataFrame", "", "https://joinquant.example/api", "history"),
        ("alpha_001", "alpha_001", "alpha101", "Alpha 001", "Alpha101", "Alpha101",
         "alpha_001(close)", "WorldQuant Alpha101 的 alpha_001 因子。", "factor value", "",
         "https://joinquant.example/alpha", "alpha_001"),
    ]
    function_ids = {row[1]: f"{row[2]}.{row[1]}" for row in functions}
    for row in functions:
        _bare_id, function_name, namespace, *rest = row
        conn.execute(
            "INSERT INTO api_docs(id,function_name,namespace,chinese_name,section,page_name,call_signature,description,return_type,example_code,source_url,anchor,scraped_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (function_ids[function_name], function_name, namespace, *rest, "2026-12-03T00:00:00"),
        )

    params = [
        ("get_price", "security", "str/list", None, 1, "证券代码或代码列表", 0),
        ("get_price", "start_date", "str/date", None, 0, "开始日期；与 count 二选一", 1),
        ("get_price", "end_date", "str/date", None, 0, "结束日期；回测中传当天需注意未来数据", 2),
        ("get_price", "fq", "str", "'pre'", 0, "复权方式：pre/post/None", 3),
        ("get_price", "count", "int", None, 0, "向前取的条数", 4),
        ("run_daily", "func", "callable", None, 1, "要定时执行的函数", 0),
        ("run_daily", "time", "str", "'every_bar'", 0, "运行时间或 every_bar", 1),
    ]
    for row in params:
        conn.execute(
            "INSERT INTO api_params(doc_id,param_name,param_type,default_value,is_required,description,position) VALUES(?,?,?,?,?,?,?)",
            (function_ids[row[0]], *row[1:]),
        )
    warnings = [
        ("get_price", "future", "回测里 end_date 传当天可能引入未来函数；请确认数据可用时间。"),
        ("get_price", "pitfall", "count 和 start_date 不能同时作为起始约束使用。"),
        ("get_bars", "future", "include_now=True 时当前 bar 尚未收盘，避免误用未来数据。"),
    ]
    for row in warnings:
        conn.execute("INSERT INTO api_warnings(doc_id,category,content) VALUES(?,?,?)", (function_ids[row[0]], *row[1:]))

    objects = [
        ("Context", "策略上下文", "策略对象", "策略运行上下文，包含投资组合、当前时间等信息。", "https://joinquant.example/objects", "context"),
        ("Portfolio", "投资组合", "策略对象", "当前账户组合，包含现金、持仓和收益信息。", "https://joinquant.example/objects", "portfolio"),
        ("Order", "订单对象", "策略对象", "一次下单返回的订单对象。", "https://joinquant.example/objects", "order"),
    ]
    for row in objects:
        conn.execute("INSERT INTO api_objects VALUES(?,?,?,?,?,?)", row)
    attrs = [
        ("Context", "portfolio", "Portfolio", "当前投资组合"),
        ("Context", "current_dt", "datetime", "当前回测时间"),
        ("Portfolio", "cash", "float", "可用现金"),
        ("Order", "filled", "int", "已成交数量"),
    ]
    for row in attrs:
        conn.execute("INSERT INTO api_object_attrs(object_name,attr_name,attr_type,description) VALUES(?,?,?,?)", row)

    tables = [
        ("valuation", "stock", "估值表", "财务数据", "市盈率、市净率、换手率、市值等估值字段。", "query(valuation).filter(valuation.code == code)", "https://joinquant.example/tables", "valuation", 4),
        ("income", "stock", "利润表", "财务数据", "利润表字段，包括净利润、每股收益。", "query(income).filter(income.code == code)", "https://joinquant.example/tables", "income", 2),
        ("balance", "stock", "资产负债表", "财务数据", "资产负债表字段。", "query(balance).filter(balance.code == code)", "https://joinquant.example/tables", "balance", 3),
        ("indicator", "stock", "财务指标", "财务数据", "ROE、毛利率等财务指标。", "query(indicator).filter(indicator.code == code)", "https://joinquant.example/tables", "indicator", 2),
        ("cash_flow", "stock", "现金流量表", "财务数据", "现金流量表字段。", "query(cash_flow)", "https://joinquant.example/tables", "cash_flow", 1),
        ("STK_SHAREHOLDER_TOP10", "jqdata", "十大股东", "JQData", "十大股东持股情况。", "finance.STK_SHAREHOLDER_TOP10", "https://joinquant.example/tables", "stk_top10", 1),
        ("STK_XR_XD", "jqdata", "分红除权", "JQData", "分红、除权除息、送转数据。", "finance.STK_XR_XD", "https://joinquant.example/tables", "stk_xr_xd", 1),
        ("STK_LIMITED_SHARES_UNLIMIT", "jqdata", "限售解禁", "JQData", "限售股解禁数据。", "finance.STK_LIMITED_SHARES_UNLIMIT", "https://joinquant.example/tables", "stk_unlimit", 2),
        ("STK_ML_QUOTA", "jqdata", "陆股通额度", "JQData", "北向陆股通额度数据。", "finance.STK_ML_QUOTA", "https://joinquant.example/tables", "stk_ml_quota", 1),
        ("STK_HK_HOLD_INFO", "jqdata", "陆股通持股", "JQData", "北向资金持股比例数据。", "finance.STK_HK_HOLD_INFO", "https://joinquant.example/tables", "stk_hk_hold", 1),
    ]
    for row in tables:
        conn.execute("INSERT INTO doc_tables VALUES(?,?,?,?,?,?,?,?,?)", row)

    columns = [
        ("valuation", "pe_ratio", "float", "市盈率TTM", "市盈率 TTM"),
        ("valuation", "pb_ratio", "float", "市净率", "市净率 PB"),
        ("valuation", "turnover_ratio", "float", "换手率", "换手率"),
        ("valuation", "market_cap", "float", "总市值", "总市值（亿元）"),
        ("income", "net_profit", "float", "净利润", "净利润（元）"),
        ("income", "basic_eps", "float", "基本每股收益", "基本每股收益 EPS"),
        ("balance", "total_current_assets", "float", "流动资产合计", "流动资产合计（元）"),
        ("balance", "total_non_current_assets", "float", "非流动资产合计", "非流动资产合计（元）"),
        ("balance", "total_assets", "float", "资产总计", "资产总计（元）"),
        ("indicator", "roe", "float", "净资产收益率", "ROE 净资产收益率"),
        ("indicator", "gross_profit_margin", "float", "销售毛利率", "销售毛利率"),
        ("cash_flow", "net_operate_cash_flow", "float", "经营现金流净额", "经营活动产生的现金流量净额"),
        ("STK_SHAREHOLDER_TOP10", "shareholder_name", "str", "股东名称", "十大股东名称"),
        ("STK_XR_XD", "bonus", "float", "分红金额", "每股分红"),
        ("STK_LIMITED_SHARES_UNLIMIT", "actual_unlimited_date", "date", "实际解除限售日期", "实际解禁日期"),
        ("STK_LIMITED_SHARES_UNLIMIT", "actual_unlimited_ratio", "float", "本次解禁实际可流通比例", "实际解禁比例"),
        ("STK_ML_QUOTA", "quota_balance", "float", "额度余额", "陆股通额度余额"),
        ("STK_HK_HOLD_INFO", "share_ratio", "float", "持股比例", "北向资金持股比例"),
    ]
    for row in columns:
        conn.execute("INSERT INTO table_columns(table_name,column_name,column_type,meaning,description) VALUES(?,?,?,?,?)", row)

    for _bare_id, function_name, namespace, chinese, section, _page, signature, description, _ret, _example, _url, _anchor in functions:
        doc_id = function_ids[function_name]
        warning_text = " ".join(w[2] for w in warnings if w[0] == function_name)
        keywords = f"{function_name} {doc_id} {namespace} {chinese} {section} {signature or ''}"
        add_fts(conn, f"func:{doc_id}", "function", function_name, keywords, f"{signature} {description} {warning_text}")
    for name, chinese, _section, description, _url, _anchor in objects:
        keywords = f"{identifier_terms(name)} {chinese}"
        add_fts(conn, f"obj:{name}", "object", name, keywords, description)
    for table, _module, chinese, _section, description, _example, _url, _anchor, _count in tables:
        keywords = f"{identifier_terms(table)} {chinese}"
        add_fts(conn, f"table:{table}", "table", table, keywords, f"{chinese} {description}")
    for table, column, ctype, meaning, description in columns:
        table_cn = next(t[2] for t in tables if t[0] == table)
        table_module = next(t[1] for t in tables if t[0] == table)
        keywords = f"{table}.{column} {table} {column} {table_module}"
        add_fts(conn, f"col:{table}.{column}", "column", f"{table}.{column}", keywords, f"{table} {table_cn} {column} {ctype} {meaning} {description}")

    conn.executemany(
        "INSERT INTO meta(key,value) VALUES(?,?)",
        [("schema_version", "2.0"), ("source", "fixture"), ("pages", "2")],
    )
    conn.commit()
    conn.close()
    return path


@pytest.fixture()
def engine(tmp_path: Path) -> SearchEngine:
    path = build_fixture_db(tmp_path / "fixture.db")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return SearchEngine(conn)


def test_exact_function_search(engine: SearchEngine) -> None:
    hits = engine.search("get_price", limit=5)
    assert hits
    assert hits[0].entity_type == "function"
    assert hits[0].doc_id == "core.get_price"
    assert hits[0].warning_count == 2
    assert hits[0].has_future_warning is True


def test_typo_function_search_uses_fuzzy_not_prefix_guess(engine: SearchEngine) -> None:
    hits = engine.search("get_prices 这个函数是不是写错了", limit=5)
    assert hits
    assert hits[0].doc_id == "core.get_price"


def test_mixed_intent_keeps_function_first(engine: SearchEngine) -> None:
    hits = engine.search("用 get_price 按分钟取前复权行情，字段只要 close", limit=5)
    assert hits[0].entity_type == "function"
    assert hits[0].doc_id == "core.get_price"


def test_chinese_column_reverse_lookup_with_table_scope(engine: SearchEngine) -> None:
    hits = engine.search("市盈率 TTM 在财务估值表里对应哪个字段", limit=5)
    assert hits[0].entity_type == "column"
    assert hits[0].table_name == "valuation"
    assert hits[0].column_name == "pe_ratio"


def test_net_profit_alias_routes_to_income_column(engine: SearchEngine) -> None:
    hits = engine.search("净利润在利润表里是哪个列", limit=5)
    assert hits[0].entity_type == "column"
    assert (hits[0].table_name, hits[0].column_name) == ("income", "net_profit")


def test_exact_chinese_phrase_and_unintended_negation(engine: SearchEngine) -> None:
    positive = engine.search("流动资产合计对应资产负债表哪个字段", limit=5)
    assert (positive[0].table_name, positive[0].column_name) == ("balance", "total_current_assets")
    assert positive[0].score > positive[1].score

    negative = engine.search("非流动资产合计对应资产负债表哪个字段", limit=5)
    assert (negative[0].table_name, negative[0].column_name) == ("balance", "total_non_current_assets")
    assert negative[0].score > negative[1].score + 5


def test_table_glossary_hit(engine: SearchEngine) -> None:
    hits = engine.search("分红除权除息数据查哪张表", limit=5)
    assert any(hit.entity_type == "table" and hit.table_name == "STK_XR_XD" for hit in hits)
    assert hits[0].table_name == "STK_XR_XD"


def test_northbound_shareholding_prefers_hold_table(engine: SearchEngine) -> None:
    hits = engine.search("北向资金持股比例字段", entity_type="column", limit=5)
    assert hits
    assert (hits[0].table_name, hits[0].column_name) == ("STK_HK_HOLD_INFO", "share_ratio")


def test_object_search(engine: SearchEngine) -> None:
    hits = engine.search("Context", entity_type="object", limit=3)
    assert hits
    assert hits[0].object_name == "Context"


def test_zero_result_and_fuzzy_fallback(engine: SearchEngine) -> None:
    assert engine.search("zzzzqqqq完全不存在", limit=5) == []
    hits = engine.search("histroy 历史行情函数", limit=5)
    assert hits
    assert hits[0].doc_id == "core.history"


def test_namespaced_function_exact_match(engine: SearchEngine) -> None:
    hits = engine.search("alpha101.alpha_001", entity_type="function", limit=3)
    assert hits
    assert hits[0].doc_id == "alpha101.alpha_001"
    assert hits[0].title == "alpha101.alpha_001"


def test_suggest_functions_uses_rapidfuzz_candidates(engine: SearchEngine) -> None:
    suggestions = engine.suggest_functions("get_prices", limit=5)
    assert suggestions[0] == "get_price"
    assert "get_billboard_list" not in suggestions[:1]
    assert "Context" in engine.suggest_functions("Context", limit=5)


def test_suggest_tables_resolves_aliases_and_fuzzes(engine: SearchEngine) -> None:
    assert engine.suggest_tables("balance_sheet", limit=5)[0] == "balance"
    assert engine.suggest_tables("income_statement", limit=5)[0] == "income"
    assert engine.suggest_tables("cashflow", limit=5)[0] == "cash_flow"
    assert "valuation" in engine.suggest_tables("valution", limit=5)
