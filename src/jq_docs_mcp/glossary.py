"""JoinQuant / A-share bilingual quant glossary and table aliases."""

from __future__ import annotations

import re

ALIASES: list[dict] = [
    {"surface": ["市盈率", "pe", "pe_ttm", "pettm", "市盈"],
     "expands": ["valuation", "pe_ratio", "市盈率"], "hints": []},
    {"surface": ["市净率", "pb", "pb_mrq"],
     "expands": ["valuation", "pb_ratio", "市净率"], "hints": []},
    {"surface": ["市销率", "ps", "ps_ttm"],
     "expands": ["valuation", "ps_ratio", "市销率"], "hints": []},
    {"surface": ["市现率", "pcf"],
     "expands": ["valuation", "pcf_ratio", "市现率"], "hints": []},
    {"surface": ["换手率", "turnover"],
     "expands": ["valuation", "turnover_ratio", "换手率"], "hints": []},
    {"surface": ["净利润", "net profit"],
     "expands": ["income", "net_profit", "净利润"], "hints": []},
    {"surface": ["roe", "净资产收益率"],
     "expands": ["indicator", "roe", "净资产收益率"], "hints": []},
    {"surface": ["roa", "总资产收益率", "资产回报率"],
     "expands": ["indicator", "roa", "总资产收益率"], "hints": []},
    {"surface": ["eps", "每股收益"],
     "expands": ["income", "eps", "basic_eps", "每股收益"], "hints": []},
    {"surface": ["bps", "每股净资产"],
     "expands": ["bps", "每股净资产"], "hints": []},
    {"surface": ["总市值", "市值"],
     "expands": ["valuation", "market_cap", "总市值"], "hints": []},
    {"surface": ["流通市值"],
     "expands": ["valuation", "circulating_market_cap", "流通市值"], "hints": []},
    {"surface": ["股息率", "分红率"],
     "expands": ["dividend_yield", "股息率"], "hints": []},
    {"surface": ["销售毛利率", "毛利率"],
     "expands": ["indicator", "gross_profit_margin", "销售毛利率"], "hints": []},
    {"surface": ["日期", "解禁日期", "解除限售日期"],
     "expands": ["date", "day", "日期"], "hints": []},
    {"surface": ["比例", "比率"],
     "expands": ["ratio", "比例", "比率"], "hints": []},
    {"surface": ["复权", "前复权", "后复权", "不复权"],
     "expands": ["fq", "pre", "post", "复权", "动态复权"], "hints": []},
    {"surface": ["停牌", "停复牌"],
     "expands": ["paused", "停牌"], "hints": []},
    {"surface": ["涨跌停", "涨停", "跌停", "涨跌停价"],
     "expands": ["high_limit", "low_limit", "涨跌停"], "hints": []},
    {"surface": ["龙虎榜", "买卖席位"],
     "expands": ["billboard", "龙虎榜"], "hints": ["function:get_billboard_list"]},
    {"surface": ["融资融券", "两融", "融券", "融资余额"],
     "expands": ["mtss", "margin", "融资融券"], "hints": ["function:get_mtss"]},
    {"surface": ["北向资金持股", "北向持股", "陆股通持股", "沪深港通持股"],
     "expands": ["STK_HK_HOLD_INFO", "hk_hold", "持股比例", "持股数量"],
     "hints": ["table:STK_HK_HOLD_INFO"]},
    {"surface": ["北向", "北向资金", "陆股通", "沪股通", "深股通", "市场通"],
     "expands": ["STK_ML_QUOTA", "STK_HK_HOLD_INFO", "hk_hold", "市场通", "持股比例"],
     "hints": ["table:STK_ML_QUOTA", "table:STK_HK_HOLD_INFO"]},
    {"surface": ["分红", "除权", "除息", "送股", "送转", "转增", "派息"],
     "expands": ["xr_xd", "STK_XR_XD", "分红", "除权", "送转"], "hints": ["table:STK_XR_XD"]},
    {"surface": ["限售", "解禁", "限售股", "大小非"],
     "expands": ["limited_shares", "unlimit", "STK_LIMITED_SHARES_UNLIMIT", "解禁"],
     "hints": ["table:STK_LIMITED_SHARES_UNLIMIT"]},
    {"surface": ["十大股东", "前十大股东", "股东持股"],
     "expands": ["STK_SHAREHOLDER_TOP10", "shareholder", "十大股东"],
     "hints": ["table:STK_SHAREHOLDER_TOP10"]},
    {"surface": ["股东户数", "户数"],
     "expands": ["STK_HOLDER_NUM", "holder_num", "股东户数"],
     "hints": ["table:STK_HOLDER_NUM"]},
    {"surface": ["股权质押", "质押"],
     "expands": ["STK_SHARES_PLEDGE", "pledge", "质押"],
     "hints": ["table:STK_SHARES_PLEDGE"]},
    {"surface": ["定时", "定时任务", "定时运行", "每天", "收盘前"],
     "expands": ["run_daily", "run_weekly", "run_monthly", "定时"],
     "hints": ["function:run_daily"]},
    {"surface": ["滑点", "slippage"],
     "expands": ["slippage", "set_slippage", "滑点"], "hints": ["function:set_slippage"]},
    {"surface": ["手续费", "佣金", "印花税", "交易成本"],
     "expands": ["order_cost", "set_order_cost", "commission", "佣金", "印花税"],
     "hints": ["function:set_order_cost"]},
    {"surface": ["未来函数", "未来数据", "lookahead"],
     "expands": ["avoid_future_data", "get_price", "get_bars", "未来函数", "future"],
     "hints": ["function:get_price", "function:get_bars"]},
    {"surface": ["资产负债表"],
     "expands": ["balance", "STK_BALANCE_SHEET", "资产负债表"], "hints": ["table:balance"]},
    {"surface": ["利润表", "损益表"],
     "expands": ["income", "STK_INCOME_STATEMENT", "利润表"], "hints": ["table:income"]},
    {"surface": ["现金流量表", "现金流"],
     "expands": ["cash_flow", "STK_CASHFLOW_STATEMENT", "现金流量表"], "hints": ["table:cash_flow"]},
    {"surface": ["财务指标", "指标表"],
     "expands": ["indicator", "财务指标"], "hints": ["table:indicator"]},
    {"surface": ["估值表", "财务估值表", "估值"],
     "expands": ["valuation", "估值"], "hints": ["table:valuation"]},
    {"surface": ["指数成分股", "指数权重", "成分股权重"],
     "expands": ["index_weights", "index_stocks", "权重"], "hints": []},
    {"surface": ["行业成分股", "行业分类", "行业"],
     "expands": ["industry_stocks", "industry", "行业"], "hints": []},
    {"surface": ["概念股", "概念", "概念板块"],
     "expands": ["concept_stocks", "concept", "概念"], "hints": []},
    {"surface": ["交易日", "交易日历", "trading day"],
     "expands": ["trade_days", "交易日"], "hints": []},
    {"surface": ["基准", "benchmark"],
     "expands": ["set_benchmark", "benchmark", "基准"], "hints": []},
    {"surface": ["全部证券", "所有股票", "证券列表", "标的信息"],
     "expands": ["all_securities", "securities", "证券"], "hints": []},
    {"surface": ["动态复权", "真实价格", "use_real_price"],
     "expands": ["use_real_price", "set_option", "动态复权", "真实价格"], "hints": []},
    {"surface": ["资金流", "主力资金", "超大单", "净流入"],
     "expands": ["money_flow", "资金流", "净流入"], "hints": []},
    {"surface": ["均线", "ma", "移动平均"],
     "expands": ["ma", "均线"], "hints": []},
    {"surface": ["分钟线", "分钟k线", "五分钟", "1分钟", "5分钟", "15分钟", "30分钟", "60分钟"],
     "expands": ["minute", "frequency", "分钟"], "hints": []},
    {"surface": ["快照", "snapshot", "当前数据"],
     "expands": ["current_data", "快照"], "hints": []},
    {"surface": ["调仓", "下单", "买入", "卖出", "目标市值", "目标仓位"],
     "expands": ["order", "order_target", "order_target_value", "目标价值", "调仓"], "hints": []},
    {"surface": ["历史行情", "历史数据", "k线"],
     "expands": ["history", "get_price", "get_bars", "历史数据"], "hints": []},
    {"surface": ["证券信息", "上市日期", "退市日期"],
     "expands": ["all_securities", "start_date", "end_date", "上市"], "hints": []},
]

TABLE_ALIASES = {
    "balance_sheet": "balance",
    "balancesheet": "balance",
    "balance_sheet_table": "balance",
    "资产负债表": "balance",
    "income_statement": "income",
    "profit_statement": "income",
    "profit_loss": "income",
    "利润表": "income",
    "损益表": "income",
    "cashflow": "cash_flow",
    "cash_flow_statement": "cash_flow",
    "cashflow_statement": "cash_flow",
    "现金流量表": "cash_flow",
    "valuation_table": "valuation",
    "估值表": "valuation",
    "财务估值表": "valuation",
    "financial_indicator": "indicator",
    "financial_indicators": "indicator",
    "finance_indicator": "indicator",
    "财务指标": "indicator",
    "财务指标表": "indicator",
}

_ASCII_SURFACE_RE = re.compile(r"^[a-z0-9_.-]+$", re.IGNORECASE)


def normalize_table_alias(name: str) -> str:
    return re.sub(r"[\s-]+", "_", (name or "").strip().lower())


def resolve_table_alias(name: str) -> str:
    """Return the canonical table name for a common alias, otherwise the stripped input."""
    raw = (name or "").strip()
    return TABLE_ALIASES.get(normalize_table_alias(raw), TABLE_ALIASES.get(raw, raw))


def _surface_matches(surface: str, query_lower: str) -> bool:
    s = surface.lower()
    if not s:
        return False
    if _ASCII_SURFACE_RE.match(s):
        return re.search(rf"(?<![a-z0-9_]){re.escape(s)}(?![a-z0-9_])", query_lower) is not None
    return s in query_lower


def expand(query: str) -> tuple[list[str], list[str], list[str]]:
    """Return (matched_surfaces, expansion_terms, hint_entity_ids)."""
    q = (query or "").lower()
    surfaces, terms, hints = [], [], []
    for entry in ALIASES:
        if any(_surface_matches(s, q) for s in entry["surface"]):
            surfaces.append("/".join(entry["surface"][:3]))
            terms.extend(entry["expands"])
            hints.extend(entry["hints"])
    return surfaces, list(dict.fromkeys(terms)), list(dict.fromkeys(hints))
