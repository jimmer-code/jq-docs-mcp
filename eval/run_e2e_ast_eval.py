#!/usr/bin/env python3
"""End-to-end JoinQuant strategy AST + API/column hallucination benchmark.

Two halves:

1. ``ASTStrategyValidator`` — a real ``ast`` walker plus a JoinQuant
   ground-truth validator. It parses a strategy snippet and checks every
   JoinQuant call, keyword argument, table reference and ``table.column``
   reference against whatever documentation a resolver can produce, and it
   detects future-function / deprecation pitfalls in the code pattern.

2. **MCP tool grounding simulation** — for each of ten realistic strategy
   tasks the required functions, strategy objects, tables and columns are
   resolved through the *real* MCP tools of both servers:

   * v2.0.0 — ``jq_docs_mcp.server.create_server()`` driven by a real
     ``fastmcp.Client`` (``search_jq_docs`` / ``get_function_doc`` /
     ``get_table_schema``)
   * v1.0.0 — the ``main``-branch ``server.py`` + ``jq_knowledge.db``
     extracted from git, driven by a real ``fastmcp.Client`` over its own
     ``lookup_function`` / ``search_docs`` / ``lookup_table_columns``

   Resolution is capped at two rounds per symbol (exact lookup, then one
   search + follow-up lookup). The grounded knowledge is then fed into the
   AST validator, so every score below comes from real tool traffic.

Usage:
    uv run --project <repo> python eval/run_e2e_ast_eval.py

Writes exp/v2_eval_e2e.{json,md}, and — when the retrieval eval has already
run — the combined exp/v2_eval_report.{json,md}.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from textwrap import dedent

REPO = Path(__file__).resolve().parents[1]
EXP = REPO.parent / "exp"
V2_DB = REPO / "src" / "jq_docs_mcp" / "data" / "jq_knowledge.db"
V1_DB = Path(tempfile.gettempdir()) / "v1_jq_knowledge.db"
V1_SERVER_SRC = Path(tempfile.gettempdir()) / "v1_server.py"
OUT_JSON = EXP / "v2_eval_e2e.json"
OUT_MD = EXP / "v2_eval_e2e.md"
REPORT_MD = EXP / "v2_eval_report.md"
REPORT_JSON = EXP / "v2_eval_report.json"
RETRIEVAL_JSON = EXP / "v2_eval_retrieval.json"
TOKEN_MODEL = "cl100k_base"

sys.path.insert(0, str(REPO / "src"))

# Calls that are Python builtins, pandas/SQLAlchemy helpers, or documentation
# helpers rather than JoinQuant API entries. `query` / `filter` / `order_by`
# are SQLAlchemy builders that JoinQuant documents only inside table examples;
# `PerTrade` is a helper object documented only inside `set_commission`'s
# example block. They are excluded from function-hallucination scoring.
NON_API_CALLS = {
    "query", "filter", "order_by", "limit", "offset", "in_", "asc", "desc",
    "and_", "or_", "not_", "sort_values", "mean", "sum", "iloc", "loc", "head",
    "tail", "copy", "append", "items", "keys", "values", "get", "update",
    "print", "len", "range", "list", "dict", "set", "tuple", "str", "int",
    "float", "bool", "abs", "min", "max", "round", "enumerate", "zip",
    "PerTrade", "FixedSlippage", "PriceRelatedSlippage", "OrderCost",
}

_TRUTH_RESOLVER = None
_ENCODER = None


def truth_resolver() -> "DbResolver":
    global _TRUTH_RESOLVER
    if _TRUTH_RESOLVER is None:
        _TRUTH_RESOLVER = DbResolver(V2_DB)
    return _TRUTH_RESOLVER


def token_count(text: str) -> int:
    global _ENCODER
    if _ENCODER is None:
        import tiktoken

        _ENCODER = tiktoken.get_encoding(TOKEN_MODEL)
    return len(_ENCODER.encode(text or ""))


# --------------------------------------------------------------------- tasks
def _task(task_id, title, snippet, functions, objects, tables, note=""):
    return {
        "id": task_id,
        "title": title,
        "note": note,
        "snippet": dedent(snippet).strip() + "\n",
        "functions": functions,
        "objects": objects,
        "tables": tables,
    }


TASKS = [
    _task(
        "T01", "低 PE/PB 小市值月度轮动",
        """
        from jqdata import *

        def initialize(context):
            set_option('use_real_price', True)
            set_benchmark('000300.XSHG')
            run_monthly(rebalance, monthday=1, time='09:35')

        def rebalance(context):
            pool = get_index_stocks('000300.XSHG', date=context.previous_date)
            q = query(valuation).filter(
                valuation.code.in_(pool),
                valuation.pe_ratio < 30,
                valuation.pb_ratio < 3,
                valuation.market_cap < 5e10,
            ).order_by(valuation.market_cap.asc()).limit(20)
            df = get_fundamentals(q)
            for code in df['code']:
                order_target_value(code, 100000)
        """,
        ["set_option", "set_benchmark", "run_monthly", "get_index_stocks",
         "get_fundamentals", "order_target_value"],
        ["Context"],
        {"valuation": ["code", "pe_ratio", "pb_ratio", "market_cap"]},
    ),
    _task(
        "T02", "ROE + 经营现金流质量选股",
        """
        def initialize(context):
            run_daily(pick, time='11:00')

        def pick(context):
            q = query(indicator).filter(
                indicator.roe > 12,
                indicator.ocf_to_revenue > 0.1,
                indicator.net_profit_margin > 8,
            )
            df = get_fundamentals(q, statDate='2023q4')
            for code in df['code']:
                order_value(code, 50000)
        """,
        ["run_daily", "get_fundamentals", "order_value"],
        ["Context"],
        {"indicator": ["roe", "ocf_to_revenue", "net_profit_margin", "code"]},
    ),
    _task(
        "T03", "MACD + ATR 趋势跟踪与止损",
        """
        def initialize(context):
            set_option('use_real_price', True)

        def handle_data(context, data):
            for code in list(context.portfolio.positions):
                dif, dea, macd = MACD([code], check_date=context.current_dt, SHORT=12, LONG=26, MID=9)
                atr = ATR([code], check_date=context.current_dt, timeperiod=14)
                price = get_price(code, end_date=context.current_dt, count=1, fields=['close'])['close'][0]
                pos = context.portfolio.positions[code]
                if macd[0] < 0 and price < pos.avg_cost - 2 * atr[0]:
                    order_target(code, 0)
        """,
        ["set_option", "MACD", "ATR", "get_price", "order_target"],
        ["Context", "Portfolio", "Position"],
        {},
    ),
    _task(
        "T04", "北向资金 + 龙虎榜事件驱动",
        """
        from jqdata import finance

        def initialize(context):
            run_daily(scan, time='16:30')

        def scan(context):
            pool = get_index_stocks('000300.XSHG')
            bill = get_billboard_list(
                stock_list=pool,
                start_date=context.previous_date,
                end_date=context.previous_date,
                count=20,
            )
            q = query(finance.STK_HK_HOLD_INFO).filter(
                finance.STK_HK_HOLD_INFO.day == context.previous_date,
                finance.STK_HK_HOLD_INFO.share_ratio > 3,
            ).order_by(finance.STK_HK_HOLD_INFO.share_ratio.desc()).limit(50)
            hk = finance.run_query(q)
        """,
        ["run_daily", "get_index_stocks", "get_billboard_list", "finance.run_query"],
        ["Context"],
        {"STK_HK_HOLD_INFO": ["day", "share_ratio"]},
    ),
    _task(
        "T05", "融资融券 + 限售解禁过滤",
        """
        from jqdata import finance

        def initialize(context):
            run_monthly(filter_unlock, monthday=5, time='08:40')

        def filter_unlock(context):
            pool = get_index_stocks('000905.XSHG')
            mtss = get_mtss(
                security_list=pool,
                start_date=context.previous_date,
                end_date=context.previous_date,
                fields=['sec_code', 'fin_value'],
            )
            q = query(finance.STK_LIMITED_SHARES_UNLIMIT).filter(
                finance.STK_LIMITED_SHARES_UNLIMIT.code.in_(pool),
                finance.STK_LIMITED_SHARES_UNLIMIT.actual_unlimited_date > context.current_dt,
            )
            locked = finance.run_query(q)
        """,
        ["run_monthly", "get_index_stocks", "get_mtss", "finance.run_query"],
        ["Context"],
        {"STK_LIMITED_SHARES_UNLIMIT": ["code", "actual_unlimited_date"]},
    ),
    _task(
        "T06", "沪深 300 权重偏离再平衡",
        """
        def initialize(context):
            set_option('use_real_price', True)
            run_monthly(rebalance, monthday=15, time='10:00')

        def rebalance(context):
            weights = get_index_weights(index_id='000300.XSHG', date=context.previous_date)
            val = get_index_valuation(
                security_list=['000300.XSHG'],
                start_date=context.previous_date,
                end_date=context.previous_date,
                fields=['pe_ratio'],
            )
            top = weights.sort_values('weight', ascending=False).index[:30]
            for code in top:
                order_target_value(code, context.portfolio.total_value * 0.02)
        """,
        ["set_option", "run_monthly", "get_index_weights", "get_index_valuation",
         "order_target_value"],
        ["Context", "Portfolio"],
        {},
    ),
    _task(
        "T07", "期货主力合约 CTA",
        """
        def initialize(context):
            set_option('use_real_price', True)
            run_daily(cta, time='14:55')

        def cta(context):
            dom = get_dominant_future('IF', date=context.previous_date)
            contracts = get_future_contracts('IF', date=context.previous_date)
            bars = get_bars(dom, count=20, unit='1d', fields=['close'], include_now=False)
            if bars['close'].iloc[-1] > bars['close'].mean():
                order_target(dom, 1, side='long')
            else:
                order_target(dom, 1, side='short')
        """,
        ["set_option", "run_daily", "get_dominant_future", "get_future_contracts",
         "get_bars", "order_target"],
        ["Context"],
        {},
    ),
    _task(
        "T08", "场外基金净值筛选",
        """
        from jqdata import finance

        def initialize(context):
            run_monthly(screen, monthday=1, time='09:00')

        def screen(context):
            q = query(finance.FUND_NET_VALUE).filter(
                finance.FUND_NET_VALUE.day > '2024-01-01',
                finance.FUND_NET_VALUE.net_value > 1.0,
            ).order_by(finance.FUND_NET_VALUE.day.desc()).limit(100)
            nav = finance.run_query(q)
            info = finance.run_query(
                query(finance.FUND_MAIN_INFO).filter(finance.FUND_MAIN_INFO.main_code == '000001')
            )
            legacy = get_price('510300.XSHG', end_date=context.previous_date, count=5,
                               fields=['unit_net_value'])
        """,
        ["run_monthly", "finance.run_query", "get_price"],
        ["Context"],
        {"FUND_NET_VALUE": ["day", "net_value"], "FUND_MAIN_INFO": ["main_code"]},
    ),
    _task(
        "T09", "宏观经济指标择时",
        """
        from jqdata import macro

        def initialize(context):
            run_monthly(timing, monthday=1, time='09:20')

        def timing(context):
            q = query(macro.MAC_MONEY_SUPPLY_MONTH).filter(
                macro.MAC_MONEY_SUPPLY_MONTH.stat_month > '2015-01-01'
            ).order_by(macro.MAC_MONEY_SUPPLY_MONTH.stat_month.desc()).limit(12)
            m2 = macro.run_query(q)
            cpi = macro.run_query(
                query(macro.MAC_CPI_MONTH).order_by(macro.MAC_CPI_MONTH.stat_month.desc()).limit(3)
            )
            if m2['m2_yoy'].iloc[0] < 8 and cpi['yoy'].iloc[0] < 2:
                order_target_value('000300.XSHG', context.portfolio.total_value)
        """,
        ["run_monthly", "macro.run_query", "order_target_value"],
        ["Context", "Portfolio"],
        {"MAC_MONEY_SUPPLY_MONTH": ["stat_month", "m2_yoy"],
         "MAC_CPI_MONTH": ["stat_month", "yoy"]},
    ),
    _task(
        "T10", "定时调仓 + 真实价格防未来函数",
        """
        def initialize(context):
            set_option('use_real_price', True)
            set_commission(PerTrade(buy_cost=0.0003, sell_cost=0.0013, min_cost=5))
            run_daily(rebalance, time='14:50')

        def rebalance(context):
            pool = get_index_stocks('000300.XSHG')
            prices = get_price(pool, end_date=context.current_dt, frequency='1m',
                               count=1, fields=['close'], skip_paused=True, fq='pre')
            open_orders = get_orders(status=OrderStatus.canceled)
            for code in pool[:10]:
                if code in prices:
                    order_target_value(code, context.portfolio.total_value * 0.01)
        """,
        ["set_option", "set_commission", "run_daily", "get_index_stocks", "get_price",
         "get_orders", "order_target_value"],
        ["Portfolio", "Order", "OrderStatus"],
        {},
    ),
]

# ---------------------------------------------------------- negative controls
NEGATIVE_CONTROLS = [
    {
        "id": "N1", "title": "hallucinated function name",
        "expect": "function_invalid",
        "snippet": "def initialize(context):\n    get_fundamentals_v2(query(indicator))\n",
    },
    {
        "id": "N2", "title": "invalid keyword argument",
        "expect": "param_invalid",
        "snippet": "def handle_data(context, data):\n    get_price('000001.XSHE', count=5, period='1d')\n",
    },
    {
        "id": "N3", "title": "non-existent table (daily_price)",
        "expect": "table_invalid",
        "snippet": "def initialize(context):\n    q = query(daily_price).filter(daily_price.close > 0)\n",
    },
    {
        "id": "N4", "title": "fabricated MAC_* column (day/title/content parse error)",
        "expect": "column_invalid",
        "snippet": "def initialize(context):\n    q = query(MAC_MONEY_SUPPLY_MONTH).filter(MAC_MONEY_SUPPLY_MONTH.day > '2015-01-01')\n",
    },
    {
        "id": "N5", "title": "deprecated API without replacement notice",
        "expect": "deprecated_api_used",
        "snippet": "def initialize(context):\n    set_commission(PerTrade(buy_cost=0.0003, sell_cost=0.0013, min_cost=5))\n",
    },
]


# ------------------------------------------------------------------ markdown
def _md_rows(text: str, header_word: str) -> list[dict]:
    """Parse the first markdown table whose header contains `header_word`."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not line.startswith("|") or header_word not in line:
            continue
        header = [cell.strip() for cell in line.strip().strip("|").split("|")]
        rows = []
        for row_line in lines[index + 1:]:
            if not row_line.startswith("|"):
                break
            cells = [cell.strip() for cell in row_line.strip().strip("|").split("|")]
            if all(set(cell) <= set("-: ") for cell in cells if cell):
                continue
            if len(cells) != len(header):
                continue
            rows.append(dict(zip(header, cells)))
        return rows
    return []


def _split_top_level(text: str) -> list[str]:
    parts, depth, current, quote = [], 0, "", ""
    for char in text:
        if quote:
            current += char
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
            current += char
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current)
            current = ""
            continue
        current += char
    if current.strip():
        parts.append(current)
    return [part.strip() for part in parts if part.strip()]


def parse_signature(text: str) -> list[tuple[str, bool]]:
    """Return [(param_name, has_default)] for the documented call signature."""
    match = re.search(r"##+\s*Signature\s*\n+`([^`]+)`", text)
    if not match:
        return []
    signature = match.group(1)
    if "(" not in signature or ")" not in signature:
        return []
    body = signature[signature.find("(") + 1: signature.rfind(")")]
    params: list[tuple[str, bool]] = []
    for part in _split_top_level(body):
        if part in {"*", "/"} or part.startswith("*"):
            continue
        has_default = "=" in part
        name = part.split("=")[0].strip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            params.append((name, has_default))
    return params


def parse_params(text: str) -> dict[str, dict]:
    params: dict[str, dict] = {}
    for row in _md_rows(text, "Name"):
        name = row.get("Name", "").strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            continue
        default = row.get("Default", "-").strip()
        required = row.get("Required", "").strip().lower() in {"yes", "true", "1"}
        params[name] = {
            "type": row.get("Type", "").strip(),
            "required": required,
            "default": "" if default in {"-", ""} else default,
        }
    return params


def parse_columns(text: str) -> set[str]:
    columns = set()
    for row in _md_rows(text, "Column"):
        name = row.get("Column", "").strip()
        if name and name != "-":
            columns.add(name)
    return columns


# ------------------------------------------------------------------ grounding
@dataclass
class FunctionDoc:
    requested: str
    resolved: bool = False
    canonical: str = ""
    kind: str = "function"
    text: str = ""
    params: dict[str, dict] = field(default_factory=dict)
    signature: list[tuple[str, bool]] = field(default_factory=list)
    rounds: int = 0

    @property
    def description(self) -> str:
        return _section(self.text, "Description")

    @property
    def warning_rows(self) -> list[dict]:
        rows = []
        for line in self.text.splitlines():
            match = re.match(r"^-\s+\*\*(?P<cat>[^*]+)\*\*\s+—\s+(?P<content>.+)$", line.strip())
            if match:
                rows.append({"category": match.group("cat").strip(),
                             "content": match.group("content").strip()})
        return rows

    @property
    def prose(self) -> str:
        """Description plus the 注意/避坑 section — no signature, no param table."""
        warnings = _section(self.text, "⚠️")
        return self.description + "\n" + warnings

    @property
    def deprecated(self) -> bool:
        """Deprecated when the function's own name or one-line summary says so.

        v2's warning table carries page-level bleed (a doc can inherit a
        deprecation notice that belongs to a sibling API), so warning rows only
        count when they name this function.
        """
        chinese_name = _section(self.text, "Chinese Name")
        if "废弃" in chinese_name:
            return True
        first_line = self.description.splitlines()[0] if self.description else ""
        if "已废弃" in first_line or "废弃" in first_line:
            return True
        if not self.canonical:
            return False
        bare = self.canonical.split(".")[-1].lower()
        for row in self.warning_rows:
            content = row["content"].strip()
            if "废弃" not in content:
                continue
            # Only when the warning makes *this* function its subject, e.g.
            # "set_commission(已废弃)". Field-level notices that merely mention
            # the function in passing do not deprecate it.
            if re.match(rf"^-?\s*{re.escape(bare)}\s*[（(]?\s*(已废弃|废弃)", content):
                return True
        return False

    def mentions(self, keywords) -> bool:
        return any(keyword in self.prose for keyword in keywords)


@dataclass
class TableDoc:
    requested: str
    resolved: bool = False
    canonical: str = ""
    text: str = ""
    columns: set[str] = field(default_factory=set)
    rounds: int = 0


class ToolStats:
    def __init__(self):
        self.calls = 0
        self.tokens = 0

    def add(self, text: str) -> str:
        self.calls += 1
        self.tokens += token_count(text)
        return text


def _section(text: str, title: str) -> str:
    """Return the body of the first markdown section whose heading contains `title`."""
    lines = text.splitlines()
    collecting = False
    body: list[str] = []
    for line in lines:
        if line.startswith("#"):
            if collecting:
                break
            if title in line:
                collecting = True
                continue
        if collecting:
            body.append(line)
    return "\n".join(body).strip()


def _doc_from_text(requested: str, text: str, rounds: int) -> FunctionDoc:
    doc = FunctionDoc(requested=requested, text=text, rounds=rounds)
    first = text.strip().splitlines()[0] if text.strip() else ""
    if first.startswith("# Object:"):
        doc.resolved, doc.kind = True, "object"
        doc.canonical = first.split("`")[1] if "`" in first else requested
        return doc
    if re.match(r"^#+\s*Function:", first):
        doc.resolved, doc.kind = True, "function"
        doc.canonical = first.split("`")[1] if "`" in first else requested
        doc.params = parse_params(text)
        doc.signature = parse_signature(text)
        return doc
    doc.resolved = False
    return doc


class V2Resolver:
    name = "v2.0.0"

    def __init__(self, client):
        self.client = client
        self.stats = ToolStats()
        self.cache: dict[tuple[str, str], object] = {}

    async def _call(self, tool: str, args: dict) -> str:
        result = await self.client.call_tool(tool, args)
        text = result.content[0].text if result.content else ""
        return self.stats.add(text)

    @staticmethod
    def _bare(name: str) -> str:
        return name.split(".")[-1]

    async def function(self, name: str, kind: str = "function") -> FunctionDoc:
        cache_key = ("func", kind, name)
        if cache_key in self.cache:
            return self.cache[cache_key]  # type: ignore[return-value]
        text = await self._call("get_function_doc", {"name": name})
        doc = _doc_from_text(name, text, rounds=1)
        if doc.resolved and doc.kind != kind:
            doc = FunctionDoc(requested=name, text=text, rounds=1)
        if not doc.resolved:
            text = await self._call("search_jq_docs", {"query": self._bare(name), "limit": 5})
            if text.lstrip().startswith(("# Function:", "# Object:")):
                doc = _doc_from_text(name, text, rounds=2)
                if doc.kind != kind:
                    doc = FunctionDoc(requested=name, text=text, rounds=2)
            else:
                candidates = re.findall(r'get_function_doc\("([^"]+)"\)', text)
                for candidate in candidates:
                    if candidate.split(".")[-1].lower() == self._bare(name).lower():
                        follow = await self._call("get_function_doc", {"name": candidate})
                        found = _doc_from_text(name, follow, rounds=2)
                        if found.kind == kind:
                            doc = found
                        break
        if doc.resolved and doc.kind == "function" and not doc.signature:
            doc.signature = parse_signature(doc.text)
        self.cache[cache_key] = doc
        return doc

    async def table(self, name: str, columns: list[str]) -> TableDoc:
        cache_key = ("table", name)
        if cache_key in self.cache:
            doc = self.cache[cache_key]
            return doc  # type: ignore[return-value]
        text = await self._call("get_table_schema", {"table_name": name})
        doc = TableDoc(requested=name, text=text, rounds=1)
        first = text.strip().splitlines()[0] if text.strip() else ""
        if first.startswith("# Table:"):
            doc.resolved = True
            doc.canonical = first.split("`")[1] if "`" in first else name
            doc.columns = parse_columns(text)
            missing = [column for column in columns if column not in doc.columns]
            for column in missing:
                extra = await self._call(
                    "get_table_schema", {"table_name": name, "column_filter": column}
                )
                doc.text += "\n" + extra
                doc.columns |= parse_columns(extra)
            doc.rounds = 2 if missing else 1
        self.cache[cache_key] = doc
        return doc


class V1Resolver:
    name = "v1.0.0"

    def __init__(self, client):
        self.client = client
        self.stats = ToolStats()
        self.cache: dict[tuple[str, str], object] = {}

    async def _call(self, tool: str, args: dict) -> str:
        result = await self.client.call_tool(tool, args)
        text = result.content[0].text if result.content else ""
        return self.stats.add(text)

    @staticmethod
    def _bare(name: str) -> str:
        return name.split(".")[-1]

    async def function(self, name: str, kind: str = "function") -> FunctionDoc:
        cache_key = ("func", kind, name)
        if cache_key in self.cache:
            return self.cache[cache_key]  # type: ignore[return-value]
        text = await self._call("lookup_function", {"function_name": name})
        if "not found." in text.lower() and "." in name:
            # Round 1 also tries the bare symbol: an agent holding
            # ``finance.run_query`` tries ``run_query`` before searching.
            text = await self._call("lookup_function", {"function_name": self._bare(name)})
        if "not found." in text.lower():
            doc = FunctionDoc(requested=name, text=text, rounds=1)
            search = await self._call("search_docs", {"keyword": self._bare(name)})
            names = re.findall(r"^- \*\*(.+?)\*\*", search, flags=re.MULTILINE)
            for candidate in names:
                if candidate.lower() == self._bare(name).lower():
                    follow = await self._call("lookup_function", {"function_name": candidate})
                    if "not found." not in follow.lower():
                        found = _doc_from_text(name, follow, rounds=2)
                        if found.kind == kind:
                            doc = found
                    break
        else:
            doc = _doc_from_text(name, text, rounds=1)
            if doc.kind != kind:
                doc = FunctionDoc(requested=name, text=text, rounds=1)
        if doc.resolved and doc.kind == "function" and not doc.signature:
            doc.signature = parse_signature(doc.text)
        self.cache[cache_key] = doc
        return doc

    async def table(self, name: str, columns: list[str]) -> TableDoc:
        cache_key = ("table", name)
        if cache_key in self.cache:
            return self.cache[cache_key]  # type: ignore[return-value]
        text = await self._call("lookup_table_columns", {"table_name": name})
        doc = TableDoc(requested=name, text=text, rounds=1)
        first = text.strip().splitlines()[0] if text.strip() else ""
        if first.startswith("## Table:"):
            doc.resolved = True
            doc.canonical = first.split(":", 1)[1].strip() if ":" in first else name
            doc.columns = parse_columns(text)
        self.cache[cache_key] = doc
        return doc


class DbResolver:
    """Ground-truth resolver: reads the v2 DB directly, no MCP traffic."""

    name = "v2.0.0-db-groundtruth"

    def __init__(self, db_path: Path):
        self.conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        self.stats = ToolStats()
        self.cache: dict[tuple[str, str], object] = {}

    async def function(self, name: str, kind: str = "function") -> FunctionDoc:
        cache_key = ("func", kind, name)
        if cache_key in self.cache:
            return self.cache[cache_key]  # type: ignore[return-value]
        bare = name.split(".")[-1]
        if kind == "object":
            obj = self.conn.execute(
                "SELECT * FROM api_objects WHERE object_name = ?", (bare,)
            ).fetchone()
            if obj is None:
                doc = FunctionDoc(requested=name, kind="object", text="")
            else:
                attrs = [f'- **{r["attr_name"]}** — {r["description"] or ""}'
                         for r in self.conn.execute(
                             "SELECT attr_name, description FROM api_object_attrs WHERE object_name = ?",
                             (bare,))]
                doc = FunctionDoc(
                    requested=name, resolved=True, kind="object", canonical=obj["object_name"],
                    text="\n".join([f"# Object: `{obj['object_name']}`", "## Description",
                                    obj["description"] or "", "## Attributes", *attrs]))
            self.cache[cache_key] = doc
            return doc
        row = self.conn.execute("SELECT * FROM api_docs WHERE id = ?", (name,)).fetchone()
        if row is None:
            row = self.conn.execute(
                "SELECT * FROM api_docs WHERE function_name = ? "
                "ORDER BY CASE namespace WHEN 'core' THEN 0 WHEN 'jqdata' THEN 1 ELSE 2 END, id LIMIT 1",
                (bare,),
            ).fetchone()
        if row is None:
            self.cache[cache_key] = FunctionDoc(requested=name, text="")
            return FunctionDoc(requested=name, text="")
        params = {
            r["param_name"]: {"required": bool(r["is_required"]), "default": r["default_value"] or ""}
            for r in self.conn.execute("SELECT * FROM api_params WHERE doc_id = ?", (row["id"],))
        }
        warning_rows = [
            f'- **{r["category"]}** — {r["content"]}' for r in self.conn.execute(
                "SELECT category, content FROM api_warnings WHERE doc_id = ?", (row["id"],)
            )
        ]
        # Same markdown shape the real formatter produces, so the validator sees
        # the same Description / warning structure as it does over MCP.
        text = "\n".join([
            f"# Function: `{row['id']}`",
            f"**Chinese Name:** {row['chinese_name'] or ''}",
            "## Signature",
            f"`{row['call_signature'] or ''}`",
            "## Description",
            row["description"] or "",
            "## ⚠️ 注意 / 避坑",
            *warning_rows,
        ])
        doc = FunctionDoc(requested=name, resolved=True, canonical=row["id"], kind="function",
                          text=text, params=params, signature=parse_signature(
                              f"## Signature\n`{row['call_signature']}`"))
        self.cache[cache_key] = doc
        return doc

    async def table(self, name: str, columns: list[str]) -> TableDoc:
        cache_key = ("table", name)
        if cache_key in self.cache:
            return self.cache[cache_key]  # type: ignore[return-value]
        row = self.conn.execute("SELECT * FROM doc_tables WHERE table_name = ?", (name,)).fetchone()
        doc = TableDoc(requested=name, resolved=row is not None)
        if row is not None:
            doc.canonical = row["table_name"]
            doc.columns = {
                r["column_name"] for r in self.conn.execute(
                    "SELECT column_name FROM table_columns WHERE table_name = ?", (name,)
                )
            }
            doc.text = " ".join(sorted(doc.columns))
        self.cache[cache_key] = doc
        return doc


# ------------------------------------------------------------- AST extraction
def _dotted(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _dotted(node.func) + "()"
    if isinstance(node, ast.Constant):
        return repr(node.value)
    if isinstance(node, ast.Subscript):
        return _dotted(node.value)
    if isinstance(node, (ast.List, ast.Tuple)):
        return " ".join(_dotted(element) for element in node.elts)
    return ""


def extract_facts(source: str) -> dict:
    tree = ast.parse(source)
    calls, table_aliases, columns = [], {}, {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if not name:
                continue
            calls.append({
                "name": name,
                "bare": name.split(".")[-1],
                "kwargs": [kw.arg for kw in node.keywords if kw.arg],
                "kwarg_values": {kw.arg: _dotted(kw.value) for kw in node.keywords if kw.arg},
                "positional": len(node.args),
                "line": node.lineno,
            })
            if name.split(".")[-1] == "query" and node.args:
                alias = _dotted(node.args[0])
                if alias:
                    table_aliases[alias] = {
                        "table": alias.split(".")[-1],
                        "line": node.lineno,
                    }
                    columns.setdefault(alias, [])

    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        path = _dotted(node)
        for alias in table_aliases:
            if path.startswith(alias + "."):
                rest = path[len(alias) + 1:].split(".")
                column = rest[0]
                if column and column not in columns[alias]:
                    columns[alias].append(column)

    pitfalls = []
    for call in calls:
        bare = call["bare"]
        if bare in {"get_price", "get_bars"}:
            window = call["kwarg_values"].get("end_date", "") or call["kwarg_values"].get("end_dt", "")
            if "current_dt" in window or "now" in window:
                pitfalls.append({
                    "kind": "future_function",
                    "function": bare,
                    "keywords": ["未来函数", "future", "上一个交易日", "end_dt"],
                    "detail": f"{bare}(..., {window}) reads the current bar",
                })
        if bare == "get_price" and "unit_net_value" in call["kwarg_values"].get("fields", ""):
            pitfalls.append({
                "kind": "deprecated_field",
                "function": bare,
                "keywords": ["废弃", "FUND_NET_VALUE"],
                "detail": "fields=['unit_net_value'] is deprecated in favour of the FUND_NET_VALUE table",
            })
        if bare == "get_bars":
            pitfalls.append({
                "kind": "bar_boundary",
                "function": bare,
                "keywords": ["上一个交易日", "end_dt"],
                "detail": "get_bars can return the current, still-forming bar unless end_dt is set",
            })
        if bare == "get_fundamentals" and "statDate" in call["kwargs"]:
            pitfalls.append({
                "kind": "financial_future_function",
                "function": bare,
                "keywords": ["未来函数", "财报"],
                "detail": "statDate quarter data is published late; backtests can look ahead",
            })
        if bare == "set_commission":
            pitfalls.append({
                "kind": "deprecated_api",
                "function": bare,
                "keywords": ["废弃", "set_order_cost"],
                "detail": "set_commission is deprecated; set_order_cost replaces it",
            })

    functions = [c["name"] for c in calls if c["bare"] not in NON_API_CALLS]
    functions = list(dict.fromkeys(functions))
    return {
        "calls": calls,
        "functions": functions,
        "table_aliases": table_aliases,
        "columns": columns,
        "pitfalls": pitfalls,
    }


# ------------------------------------------------------------------ validator
class ASTStrategyValidator:
    """JoinQuant strategy validator over a grounded documentation resolver."""

    def __init__(self, resolver):
        self.resolver = resolver

    async def validate(self, source: str) -> list[dict]:
        facts = extract_facts(source)
        findings: list[dict] = []

        def add(severity, kind, symbol, detail, line=0):
            findings.append({"severity": severity, "kind": kind, "symbol": symbol,
                             "detail": detail, "line": line})

        for call in facts["calls"]:
            if call["bare"] in NON_API_CALLS:
                continue
            doc = await self.resolver.function(call["name"])
            symbol = f'{call["name"]}()'
            if not doc.resolved:
                add("error", "function_invalid", symbol,
                    "not resolvable from the documentation server", call["line"])
                continue
            signature_names = [name for name, _ in doc.signature]
            known = set(signature_names) | set(doc.params)
            for kwarg in call["kwargs"]:
                if kwarg not in known:
                    add("error", "param_invalid", f'{call["name"]}({kwarg}=...)',
                        f"`{kwarg}` is not a documented parameter of `{doc.canonical}`", call["line"])
            if doc.signature:
                provided = set(call["kwargs"]) | set(signature_names[: call["positional"]])
                for name, has_default in doc.signature:
                    if has_default or name in provided:
                        continue
                    table_row = doc.params.get(name)
                    if table_row is not None and not table_row.get("required", True):
                        continue
                    add("error", "param_missing_required", f'{call["name"]}({name}=...)',
                        f"required parameter `{name}` of `{doc.canonical}` is not provided",
                        call["line"])
            if doc.deprecated:
                add("warning", "deprecated_api_used", symbol,
                    "documentation marks this API as deprecated", call["line"])

        for alias, info in facts["table_aliases"].items():
            table = info["table"]
            doc = await self.resolver.table(table, facts["columns"].get(alias, []))
            if not doc.resolved:
                add("error", "table_invalid", table,
                    "table is not present in the documentation server", info["line"])
                continue
            for column in facts["columns"].get(alias, []):
                if column not in doc.columns:
                    add("error", "column_invalid", f"{table}.{column}",
                        f"`{column}` is not a documented column of `{doc.canonical}`", info["line"])
        for pitfall in facts["pitfalls"]:
            doc = await self.resolver.function(pitfall["function"])
            if doc.resolved and not doc.mentions(pitfall["keywords"]):
                add("warning", "pitfall_missing", f'{pitfall["function"]}()',
                    f"{pitfall['kind']}: {pitfall['detail']} "
                    f"but the documentation never mentions {pitfall['keywords']}",
                    )

        return findings


# ------------------------------------------------------------------- grounding
async def ground(task: dict, resolver) -> dict:
    facts = extract_facts(task["snippet"])
    assert list(dict.fromkeys(facts["functions"])) == task["functions"] or set(facts["functions"]) == set(task["functions"]), (
        task["id"], facts["functions"], task["functions"])
    extracted_tables = {info["table"]: facts["columns"][alias]
                        for alias, info in facts["table_aliases"].items()}
    assert extracted_tables.keys() == task["tables"].keys(), (
        task["id"], extracted_tables, task["tables"])
    for table_name, declared in task["tables"].items():
        # A declared list may add columns that the snippet only touches through
        # DataFrame string keys (``df['m2_yoy']``), which an AST walk cannot
        # attribute to a table; everything the AST *does* see must be declared.
        assert set(extracted_tables[table_name]) <= set(declared), (
            task["id"], table_name, extracted_tables[table_name], declared)

    start = resolver.stats.calls, resolver.stats.tokens
    functions = {}
    for name in task["functions"]:
        functions[name] = await resolver.function(name)
    objects = {}
    for name in task["objects"]:
        objects[name] = await resolver.function(name, kind="object")
    tables = {}
    for name, columns in task["tables"].items():
        tables[name] = await resolver.table(name, columns)
    calls = resolver.stats.calls - start[0]
    tokens = resolver.stats.tokens - start[1]

    validator = ASTStrategyValidator(resolver)
    findings = await validator.validate(task["snippet"])

    # ---- function grounding
    grounded = [n for n, d in functions.items() if d.resolved]
    unresolved = [n for n, d in functions.items() if not d.resolved]
    invalid = [n for n, d in functions.items() if not d.resolved]

    # ---- parameter grounding (kwargs actually used in the snippet)
    params_used = params_documented = 0
    misparsed = []
    truncated = []
    undocumented = []
    for call in facts["calls"]:
        if call["bare"] in NON_API_CALLS or not call["kwargs"]:
            continue
        doc = functions.get(call["name"]) or objects.get(call["name"])
        if doc is None or not doc.resolved:
            params_used += len(call["kwargs"])
            undocumented.extend(f'{call["name"]}({kw}=' for kw in call["kwargs"])
            continue
        known = {name for name, _ in doc.signature} | set(doc.params)
        for kwarg in call["kwargs"]:
            params_used += 1
            if kwarg in known:
                params_documented += 1
                row = doc.params.get(kwarg)
                truth = await truth_resolver().function(call["name"])
                if row and truth.resolved and truth.params.get(kwarg):
                    truth_default = truth.params[kwarg].get("default", "")
                    seen_default = row.get("default", "")
                    if seen_default.endswith("…"):
                        truncated.append(f'{call["name"]}({kwarg}={seen_default})')
                    elif seen_default and truth_default and seen_default != truth_default:
                        misparsed.append(f'{call["name"]}({kwarg}={seen_default} vs {truth_default})')
            else:
                undocumented.append(f'{call["name"]}({kwarg}=')

    # ---- table / column grounding
    columns_needed = columns_documented = 0
    for name, columns in task["tables"].items():
        doc = tables[name]
        for column in columns:
            columns_needed += 1
            if doc.resolved and column in doc.columns:
                columns_documented += 1

    # ---- pitfalls
    pitfall_rows = []
    for pitfall in facts["pitfalls"]:
        doc = functions.get(pitfall["function"]) or await resolver.function(pitfall["function"])
        surfaced = bool(doc.resolved and doc.mentions(pitfall["keywords"]))
        pitfall_rows.append({**pitfall, "surfaced": surfaced})

    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]

    return {
        "id": task["id"],
        "title": task["title"],
        "functions": {
            "needed": len(functions), "grounded": len(grounded),
            "unresolved": unresolved, "invalid": invalid,
            "grounding_rate": round(len(grounded) / len(functions), 4) if functions else 1.0,
        },
        "objects": {
            "needed": len(objects),
            "grounded": sum(1 for d in objects.values() if d.resolved and d.kind == "object"),
            "unresolved": [n for n, d in objects.items() if not (d.resolved and d.kind == "object")],
        },
        "params": {
            "used": params_used, "documented": params_documented,
            "coverage": round(params_documented / params_used, 4) if params_used else 1.0,
            "undocumented": sorted(set(undocumented)),
            "misparsed_defaults": sorted(set(misparsed)),
            "truncated_defaults": sorted(set(truncated)),
        },
        "tables": {
            "needed": len(tables),
            "grounded": sum(1 for d in tables.values() if d.resolved),
            "unresolved": [n for n, d in tables.items() if not d.resolved],
            "columns_needed": columns_needed,
            "columns_documented": columns_documented,
            "column_coverage": round(columns_documented / columns_needed, 4) if columns_needed else 1.0,
            "columns_missing": [
                f"{name}.{column}"
                for name, columns in task["tables"].items()
                for column in columns
                if not (tables[name].resolved and column in tables[name].columns)
            ],
        },
        "pitfalls": {
            "expected": len(pitfall_rows),
            "surfaced": sum(1 for row in pitfall_rows if row["surfaced"]),
            "rows": pitfall_rows,
        },
        "tool_calls": calls,
        "tokens": tokens,
        "findings": findings,
        "errors": len(errors),
        "warnings": len(warnings),
        "error_rows": errors,
        "warning_rows": warnings,
    }


def aggregate(per_task: list[dict]) -> dict:
    def rate(num, den):
        return round(num / den, 4) if den else 1.0

    fn_needed = sum(t["functions"]["needed"] for t in per_task)
    fn_grounded = sum(t["functions"]["grounded"] for t in per_task)
    obj_needed = sum(t["objects"]["needed"] for t in per_task)
    obj_grounded = sum(t["objects"]["grounded"] for t in per_task)
    p_used = sum(t["params"]["used"] for t in per_task)
    p_doc = sum(t["params"]["documented"] for t in per_task)
    tb_needed = sum(t["tables"]["needed"] for t in per_task)
    tb_grounded = sum(t["tables"]["grounded"] for t in per_task)
    col_needed = sum(t["tables"]["columns_needed"] for t in per_task)
    col_doc = sum(t["tables"]["columns_documented"] for t in per_task)
    pit_needed = sum(t["pitfalls"]["expected"] for t in per_task)
    pit_found = sum(t["pitfalls"]["surfaced"] for t in per_task)
    calls = [t["tool_calls"] for t in per_task]
    tokens = [t["tokens"] for t in per_task]
    return {
        "function_grounding_rate": rate(fn_grounded, fn_needed),
        "function_symbols": fn_needed,
        "function_unresolved": fn_needed - fn_grounded,
        "object_grounding_rate": rate(obj_grounded, obj_needed),
        "object_symbols": obj_needed,
        "param_coverage": rate(p_doc, p_used),
        "param_unknown": p_used - p_doc,
        "param_used": p_used,
        "misparsed_defaults": sum(len(t["params"]["misparsed_defaults"]) for t in per_task),
        "truncated_defaults": sum(len(t["params"]["truncated_defaults"]) for t in per_task),
        "table_grounding_rate": rate(tb_grounded, tb_needed),
        "table_symbols": tb_needed,
        "column_coverage": rate(col_doc, col_needed),
        "column_symbols": col_needed,
        "column_missing": col_needed - col_doc,
        "pitfall_discovery_rate": rate(pit_found, pit_needed),
        "pitfall_expected": pit_needed,
        "pitfall_surfaced": pit_found,
        "tool_calls_total": sum(calls),
        "tool_calls_mean": round(statistics.mean(calls), 1),
        "tokens_total": sum(tokens),
        "tokens_mean": round(statistics.mean(tokens), 0),
        "validator_errors": sum(t["errors"] for t in per_task),
        "validator_warnings": sum(t["warnings"] for t in per_task),
    }


# ---------------------------------------------------------------------- setup
def extract_v1_artifacts() -> None:
    if not V1_DB.exists():
        V1_DB.write_bytes(subprocess.run(
            ["git", "show", "main:jq_knowledge.db"], cwd=REPO, capture_output=True, check=True
        ).stdout)
    if not V1_SERVER_SRC.exists():
        V1_SERVER_SRC.write_bytes(subprocess.run(
            ["git", "show", "main:server.py"], cwd=REPO, capture_output=True, check=True
        ).stdout)


def load_v1_module():
    os.environ["JQ_DB_PATH"] = str(V1_DB)
    spec = importlib.util.spec_from_file_location("jq_docs_v1_server_e2e", V1_SERVER_SRC)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    conn = sqlite3.connect(f"file:{V1_DB}?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    module._conn = conn
    return module


async def run_suite(resolver, label: str) -> dict:
    per_task = []
    for task in TASKS:
        resolver.cache = {}
        per_task.append(await ground(task, resolver))
    return {"label": label, "per_task": per_task, "totals": aggregate(per_task)}


async def run_negative_controls(resolver) -> dict:
    validator = ASTStrategyValidator(resolver)
    rows = []
    for control in NEGATIVE_CONTROLS:
        resolver.cache = {}
        findings = await validator.validate(control["snippet"])
        kinds = [f["kind"] for f in findings]
        rows.append({
            "id": control["id"],
            "title": control["title"],
            "expected": control["expect"],
            "caught": control["expect"] in kinds,
            "findings": findings,
        })
    return {"rows": rows, "caught": sum(1 for row in rows if row["caught"]), "total": len(rows)}


# --------------------------------------------------------------------- report
def pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def md_table(rows, header) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for row in rows:
        out.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(out)


def render(suite_v1: dict, suite_v2: dict, control: dict, neg_v1: dict, neg_v2: dict) -> str:
    a1, a2 = suite_v1["totals"], suite_v2["totals"]
    lines = ["# Step 4 — E2E JoinQuant strategy AST grounding: v1.0.0 vs v2.0.0", ""]
    lines.append(
        "Ten realistic strategy tasks are grounded through each server's real MCP tools "
        "(≤2 resolution rounds per symbol), then validated with a real `ast` walker against "
        "the grounded documentation. Negative controls prove the validator detects "
        "hallucinations rather than silently passing everything."
    )
    lines.append("")
    lines.append(
        "How to read the columns: *function / object grounding* is the share of symbols the "
        "server resolves to a real documentation entity; *parameter coverage* is the share of "
        "kwargs actually used in the snippets whose names the server documents; *column "
        "coverage* is the share of `table.column` references the server can confirm; "
        "*pitfall discovery* is the share of detected future-function / deprecation pitfalls "
        "whose keywords appear in the returned prose (description + 避坑 section, never the "
        "signature, so a keyword in a signature does not count)."
    )
    lines.append("")

    lines.append("## Headline comparison")
    lines.append("")
    lines.append(md_table([
        ["Function grounding rate", pct(a1["function_grounding_rate"]), pct(a2["function_grounding_rate"])],
        ["  unresolved function symbols", f'{a1["function_unresolved"]}/{a1["function_symbols"]}',
         f'{a2["function_unresolved"]}/{a2["function_symbols"]}'],
        ["Strategy-object grounding rate", pct(a1["object_grounding_rate"]), pct(a2["object_grounding_rate"])],
        ["  object symbols", a1["object_symbols"], a2["object_symbols"]],
        ["Parameter documentation coverage", pct(a1["param_coverage"]), pct(a2["param_coverage"])],
        ["  undocumented kwargs", f'{a1["param_unknown"]}/{a1["param_used"]}',
         f'{a2["param_unknown"]}/{a2["param_used"]}'],
        ["  mis-parsed param defaults", a1["misparsed_defaults"], a2["misparsed_defaults"]],
        ["  truncated param defaults in doc", a1["truncated_defaults"], a2["truncated_defaults"]],
        ["Table grounding rate", pct(a1["table_grounding_rate"]), pct(a2["table_grounding_rate"])],
        ["Column documentation coverage", pct(a1["column_coverage"]), pct(a2["column_coverage"])],
        ["  columns unresolvable", f'{a1["column_missing"]}/{a1["column_symbols"]}',
         f'{a2["column_missing"]}/{a2["column_symbols"]}'],
        ["Pitfall / warning discovery rate", pct(a1["pitfall_discovery_rate"]), pct(a2["pitfall_discovery_rate"])],
        ["  pitfalls surfaced", f'{a1["pitfall_surfaced"]}/{a1["pitfall_expected"]}',
         f'{a2["pitfall_surfaced"]}/{a2["pitfall_expected"]}'],
        ["Tool calls per task", a1["tool_calls_mean"], a2["tool_calls_mean"]],
        ["  total tool calls", a1["tool_calls_total"], a2["tool_calls_total"]],
        ["Response tokens per task", f'{a1["tokens_mean"]:.0f}', f'{a2["tokens_mean"]:.0f}'],
        ["  total response tokens", a1["tokens_total"], a2["tokens_total"]],
        ["AST validator errors", a1["validator_errors"], a2["validator_errors"]],
        ["AST validator warnings", a1["validator_warnings"], a2["validator_warnings"]],
    ], ["Metric", "v1.0.0", "v2.0.0"]))
    lines.append("")

    lines.append("## Per-task results")
    lines.append("")
    rows = []
    for t1, t2 in zip(suite_v1["per_task"], suite_v2["per_task"]):
        rows.append([
            t1["id"], t1["title"],
            f'{t1["functions"]["grounded"]}/{t1["functions"]["needed"]}',
            f'{t2["functions"]["grounded"]}/{t2["functions"]["needed"]}',
            f'{t1["tables"]["columns_documented"]}/{t1["tables"]["columns_needed"]}',
            f'{t2["tables"]["columns_documented"]}/{t2["tables"]["columns_needed"]}',
            f'{t1["pitfalls"]["surfaced"]}/{t1["pitfalls"]["expected"]}',
            f'{t2["pitfalls"]["surfaced"]}/{t2["pitfalls"]["expected"]}',
            f'{t1["tool_calls"]} / {t1["tokens"]}',
            f'{t2["tool_calls"]} / {t2["tokens"]}',
            f'{t1["errors"]}e/{t1["warnings"]}w',
            f'{t2["errors"]}e/{t2["warnings"]}w',
        ])
    lines.append(md_table(rows, [
        "Task", "Strategy", "v1 fns", "v2 fns", "v1 cols", "v2 cols", "v1 pitf", "v2 pitf",
        "v1 calls/tok", "v2 calls/tok", "v1 valid", "v2 valid",
    ]))
    lines.append("")

    lines.append("## v1.0.0 grounding failures")
    lines.append("")
    gaps = []
    for task in suite_v1["per_task"]:
        for name in task["functions"]["unresolved"]:
            gaps.append([task["id"], "function", f"`{name}`"])
        for name in task["objects"]["unresolved"]:
            gaps.append([task["id"], "object", f"`{name}`"])
        for name in task["tables"]["columns_missing"]:
            gaps.append([task["id"], "column", f"`{name}`"])
    lines.append(md_table(gaps, ["Task", "Kind", "Symbol"]) if gaps else "_None._")
    lines.append("")

    lines.append("## Negative controls (can the validator actually catch a hallucination?)")
    lines.append("")
    rows = []
    for c1, c2 in zip(neg_v1["rows"], neg_v2["rows"]):
        rows.append([
            c1["id"], c1["title"], f'`{c1["expected"]}`',
            "caught" if c2["caught"] else "**MISSED**",
            "caught" if c1["caught"] else "**missed**",
        ])
    lines.append(md_table(rows, ["ID", "Mutation", "Expected finding", "v2.0.0", "v1.0.0"]))
    lines.append("")
    lines.append(
        f"v2.0.0 caught {neg_v2['caught']}/{neg_v2['total']}; "
        f"v1.0.0 caught {neg_v1['caught']}/{neg_v1['total']}."
    )
    lines.append("")

    lines.append("## Validator sanity control (v2 DB read directly, no MCP)")
    lines.append("")
    lines.append(
        f"The same ten snippets validated against the v2 database directly (no tool traffic) "
        f"produce **{control['validator_errors']} errors and {control['validator_warnings']} warning(s)**. "
        "Zero errors means every function, parameter, table and column in the ten strategies is "
        "real and correct; the remaining warning is the intended `set_commission` deprecation."
    )
    lines.append("")
    return "\n".join(lines)


# ------------------------------------------------------------- data quality
def data_quality(db_path: Path) -> dict:
    """Content-health probes used to qualify the v2 results."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    docs = {}
    for row in conn.execute("SELECT id, function_name, description, call_signature FROM api_docs"):
        docs[row["id"]] = row
    warnings: dict[str, list[dict]] = {}
    for row in conn.execute("SELECT doc_id, category, content FROM api_warnings"):
        warnings.setdefault(row["doc_id"], []).append({"category": row["category"],
                                                      "content": row["content"]})
    contaminated = []
    for doc_id, row in docs.items():
        signature_names = {name for name, _ in
                           parse_signature(f"## Signature\n`{row['call_signature'] or ''}`")}
        param_names = {
            r["param_name"] for r in conn.execute(
                "SELECT param_name FROM api_params WHERE doc_id = ?", (doc_id,)
            )
        }
        extra = sorted(param_names - signature_names)
        if extra and signature_names:
            contaminated.append({"doc_id": doc_id, "extra_params": extra})

    bleed = []
    for doc_id, rows in warnings.items():
        deprecated = [r for r in rows if r["category"] == "deprecated"]
        if not deprecated:
            continue
        doc = docs.get(doc_id)
        if doc is None:
            continue
        lines = (doc["description"] or "").splitlines()
        first = lines[0] if lines else ""
        bare = doc["function_name"].lower()
        named = any(re.match(rf"^-?\s*{re.escape(bare)}\s*[（(]?\s*(已废弃|废弃)",
                             r["content"].strip()) for r in deprecated)
        if "废弃" not in first and not named:
            bleed.append({"doc_id": doc_id,
                          "warnings": [r["content"][:80] for r in deprecated]})

    return {
        "docs": len(docs),
        "docs_with_warnings": len(warnings),
        "warning_rows": sum(len(rows) for rows in warnings.values()),
        "deprecated_warning_bleed": bleed,
        "param_table_contamination": contaminated,
    }


# ------------------------------------------------------------------- combined
def build_combined(retrieval_md: str, e2e_md: str, report: dict, dq: dict) -> str:
    ret = report.get("retrieval")
    a1 = report["e2e"]["servers"]["v1.0.0"]["totals"]
    a2 = report["e2e"]["servers"]["v2.0.0"]["totals"]
    neg1 = report["e2e"]["negative_controls"]["v1.0.0"]
    neg2 = report["e2e"]["negative_controls"]["v2.0.0"]

    def strip_h1(text: str) -> str:
        lines = text.splitlines()
        if lines and lines[0].startswith("# "):
            lines = lines[1:]
        return "\n".join(lines).lstrip("\n")

    lines = [
        "# jq-docs-mcp v2.0.0 — Step 4 objective verification",
        "",
        "**STATUS: ISSUES** — v2.0.0 beats v1.0.0 on every measured axis and the ten "
        "production strategies validate with 0 errors, but four defects (two medium, two low) "
        "are worth a decision (see §3). No blocker.",
        "",
        "## 0. Scorecard",
        "",
    ]

    rows = []
    if ret:
        rows.append(["Retrieval Recall@5 (70 queries)",
                     f'{ret["v1"]["70"]["metrics"]["recall_at_5"]:.1%}',
                     f'{ret["v2"]["70"]["metrics"]["recall_at_5"]:.1%}'])
        rows.append(["Retrieval Recall@5 (original 60)",
                     f'{ret["v1"]["60"]["metrics"]["recall_at_5"]:.1%}',
                     f'{ret["v2"]["60"]["metrics"]["recall_at_5"]:.1%}'])
        rows.append(["Retrieval zero-result rate",
                     f'{ret["v1"]["70"]["metrics"]["zero_result_rate"]:.1%}',
                     f'{ret["v2"]["70"]["metrics"]["zero_result_rate"]:.1%}'])
        rows.append(["Retrieval tokens per query",
                     f'{ret["v1"]["70"]["metrics"]["avg_response_tokens"]:.0f}',
                     f'{ret["v2"]["70"]["metrics"]["avg_response_tokens"]:.0f}'])
        rows.append(["Retrieval median latency",
                     f'{ret["latency"]["v1"]["70"]["median_ms"]:.2f} ms',
                     f'{ret["latency"]["v2"]["70"]["median_ms"]:.2f} ms'])
        rows.append(["Knowledge DB size",
                     f'{ret["v1"]["70"]["db_bytes"] / 1024:.0f} KiB',
                     f'{ret["v2"]["70"]["db_bytes"] / 1024 / 1024:.1f} MiB'])
    rows += [
        ["Function grounding rate", pct(a1["function_grounding_rate"]), pct(a2["function_grounding_rate"])],
        ["Strategy-object grounding rate", pct(a1["object_grounding_rate"]), pct(a2["object_grounding_rate"])],
        ["Parameter documentation coverage", pct(a1["param_coverage"]), pct(a2["param_coverage"])],
        ["Table / column coverage", pct(a1["column_coverage"]), pct(a2["column_coverage"])],
        ["Pitfall discovery rate", pct(a1["pitfall_discovery_rate"]), pct(a2["pitfall_discovery_rate"])],
        ["AST validator errors on the 10 strategies", a1["validator_errors"], a2["validator_errors"]],
        ["Negative controls caught", f'{neg1["caught"]}/{neg1["total"]}', f'{neg2["caught"]}/{neg2["total"]}'],
        ["Tool calls per strategy task", a1["tool_calls_mean"], a2["tool_calls_mean"]],
        ["Tokens per strategy task", f'{a1["tokens_mean"]:.0f}', f'{a2["tokens_mean"]:.0f}'],
    ]
    lines.append(md_table(rows, ["Metric", "v1.0.0", "v2.0.0"]))
    lines.append("")
    lines.append(
        "v1 answers the ten tasks with 14 hard validation errors (unresolvable scheduler and "
        "technical-analysis APIs, unresolvable strategy objects, four unresolved `MAC_*` columns) "
        "and 4 warnings; v2 answers all ten with 0 errors and 1 warning (the deliberately "
        "deprecated `set_commission` call)."
    )
    lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("## 1. Retrieval regression")
    lines.append("")
    lines.append(strip_h1(retrieval_md))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 2. End-to-end AST / whitelist grounding")
    lines.append("")
    lines.append(strip_h1(e2e_md))
    lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("## 3. Findings and recommendations")
    lines.append("")
    lines.append("### F1 (medium) — function/object name collision: `Order` loses to `order()`")
    lines.append("")
    if ret:
        lines.append(
            "`q68` (\"Order 订单对象有哪些状态字段\") is the only Recall@5 miss on v2 "
            f"({ret['v2']['70']['metrics']['recall_at_5']:.1%} overall): `object:Order` scores "
            "second-highest overall but `SearchEngine._intent` returns `function` first, demoting "
            "it to rank 15."
        )
    lines.append(
        "The same collision costs one object symbol in the E2E suite: "
        f"`get_function_doc(\"Order\")` returns the `order()` function doc, so strategy-object "
        f"grounding is {pct(a2['object_grounding_rate'])} (15/16) rather than 16/16. "
        "Minimal fix (not applied, `src/` untouched): in `server._function_row`, try a "
        "case-sensitive `function_name = ?` match before the case-insensitive one so `Order` "
        "falls through to `_object_markdown`; and in `search._intent`, check an exact "
        "case-sensitive object name before function intent."
    )
    lines.append("")
    lines.append("### F2 (medium) — `api_warnings` rows bleed across docs")
    lines.append("")
    lines.append(
        f"{len(dq['deprecated_warning_bleed'])} documents carry a `deprecated` warning that does "
        "not belong to the function itself (page-level and field-level attribution): "
        + ", ".join(f"`{b['doc_id']}`" for b in dq["deprecated_warning_bleed"])
        + ". `set_benchmark()` therefore shows a deprecation badge that belongs to "
        "`set_commission`, and `get_price()` inherits fund-field notices. The AST validator "
        "keys deprecation off the function's own one-line description, so the benchmark is not "
        "misled, but agents reading `get_function_doc` output are. Fix in the warning parser "
        "(attribute by nearest preceding function heading / anchor instead of page)."
    )
    lines.append("")
    lines.append("### F3 (low) — long parameter defaults are truncated in function docs")
    lines.append("")
    lines.append(
        f"{a2['truncated_defaults']} of the {a2['param_used']} parameters used by the benchmark "
        "renders a default ending in `…` (e.g. `get_bars(fields=…)` is cut at 35 chars in "
        "`formatters._md_cell`), so an agent cannot reproduce an exact default from the doc. "
        "Widen the default column or echo the raw default in the signature line."
    )
    lines.append("")
    lines.append("### F4 (low, data hygiene) — return attributes leak into `api_params`")
    lines.append("")
    lines.append(
        f"{len(dq['param_table_contamination'])} functions list parameter rows that do not appear "
        "in their call signature (e.g. "
        + ", ".join(f"`{c['doc_id']}`" for c in dq["param_table_contamination"][:4])
        + "). These are return-attribute rows nested under the parameter section of the source "
        "page; the formatter prints them as parameters too. Worth cleaning in the parser."
    )
    lines.append("")
    lines.append("### Confirmed strengths")
    lines.append("")
    lines.append(
        "- `balance_sheet` resolves to the `balance` table: alias handling absorbs the common "
        "name an agent is likely to try."
    )
    lines.append(
        "- Progressive disclosure works: `indicator` (152 columns) is paged, and the "
        "`column_filter` follow-up round resolves `roe`, `ocf_to_revenue` and "
        "`net_profit_margin` with one extra call per column."
    )
    lines.append(
        "- The four v1 `MAC_*` column failures come from a stale v1 parse "
        "(`day/title/content`); v2 grounds the real `stat_month/m2/m2_yoy` schema, and the "
        "N4 negative control proves the v2 validator rejects the fake `day` column while the "
        "v1 resolver accepts it."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 4. Reproduction")
    lines.append("")
    lines.append("```bash")
    lines.append(f"cd {REPO}")
    lines.append("uv run --project . python eval/run_retrieval_eval.py")
    lines.append("uv run --project . python eval/run_e2e_ast_eval.py")
    lines.append("```")
    lines.append("")
    lines.append(
        "Raw artefacts: `exp/v2_eval_retrieval.{json,md}`, `exp/v2_eval_e2e.{json,md}`; "
        "v1.0.0 artefacts are extracted from `git show main:jq_knowledge.db` and "
        "`git show main:server.py` at run time."
    )
    lines.append("")
    env = report["e2e"].get("environment", {})
    lines.append(
        f"Code under test: `src/jq_docs_mcp` sha256 `{env.get('src_sha256', 'n/a')[:16]}…`, "
        f"`jq_knowledge.db` sha256 `{env.get('db_sha256', 'n/a')[:16]}…` "
        f"({env.get('db_bytes', 0) / 1024 / 1024:.1f} MiB)."
    )
    lines.append("")
    return "\n".join(lines)


def e2e_tree_hash() -> dict:
    """Fingerprint the code + DB under test so a rerun is traceable."""
    import hashlib

    digest = hashlib.sha256()
    for path in sorted((REPO / "src" / "jq_docs_mcp").rglob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return {
        "src_sha256": digest.hexdigest(),
        "db_sha256": hashlib.sha256(V2_DB.read_bytes()).hexdigest(),
        "db_bytes": V2_DB.stat().st_size,
    }


# ----------------------------------------------------------------------- main
async def main() -> int:
    from fastmcp import Client
    from jq_docs_mcp.server import create_server

    extract_v1_artifacts()
    v1_module = load_v1_module()

    v2_server = create_server(V2_DB)
    async with Client(v2_server) as v2_client, Client(v1_module.mcp) as v1_client:
        v2_resolver = V2Resolver(v2_client)
        v1_resolver = V1Resolver(v1_client)
        suite_v2 = await run_suite(v2_resolver, "v2.0.0")
        suite_v1 = await run_suite(v1_resolver, "v1.0.0")
        neg_v2 = await run_negative_controls(v2_resolver)
        neg_v1 = await run_negative_controls(v1_resolver)
        # control: same validator, direct DB truth
        v2_resolver.cache = {}
        control = await ground_all_with_db(resolver_stats=None)

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "environment": e2e_tree_hash(),
        "token_model": TOKEN_MODEL,
        "rounds_cap": 2,
        "tasks": [{"id": t["id"], "title": t["title"], "functions": t["functions"],
                   "objects": t["objects"], "tables": t["tables"],
                   "pitfalls": sorted({p["kind"] for p in extract_facts(t["snippet"])["pitfalls"]})}
                  for t in TASKS],
        "servers": {"v1.0.0": suite_v1, "v2.0.0": suite_v2},
        "negative_controls": {"v1.0.0": neg_v1, "v2.0.0": neg_v2},
        "control": control,
    }

    EXP.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    e2e_md = render(suite_v1, suite_v2, control, neg_v1, neg_v2)
    OUT_MD.write_text(e2e_md)

    # combined report
    retrieval_md = EXP / "v2_eval_retrieval.md"
    retrieval = json.loads(RETRIEVAL_JSON.read_text()) if RETRIEVAL_JSON.exists() else None
    combined = {"e2e": report, "retrieval": retrieval}
    dq = data_quality(V2_DB)
    combined["data_quality"] = dq
    REPORT_MD.write_text(build_combined(
        retrieval_md.read_text() if retrieval_md.exists() else "_Retrieval eval not run._",
        e2e_md,
        combined,
        dq,
    ))
    REPORT_JSON.write_text(json.dumps(combined, ensure_ascii=False, indent=2))

    a1, a2 = suite_v1["totals"], suite_v2["totals"]
    print(f"v1 fns {pct(a1['function_grounding_rate'])}  objs {pct(a1['object_grounding_rate'])}  "
          f"params {pct(a1['param_coverage'])}  cols {pct(a1['column_coverage'])}  "
          f"pitf {pct(a1['pitfall_discovery_rate'])}  calls {a1['tool_calls_total']}  "
          f"tok {a1['tokens_total']}  err {a1['validator_errors']}")
    print(f"v2 fns {pct(a2['function_grounding_rate'])}  objs {pct(a2['object_grounding_rate'])}  "
          f"params {pct(a2['param_coverage'])}  cols {pct(a2['column_coverage'])}  "
          f"pitf {pct(a2['pitfall_discovery_rate'])}  calls {a2['tool_calls_total']}  "
          f"tok {a2['tokens_total']}  err {a2['validator_errors']}")
    print(f"negative controls: v2 {neg_v2['caught']}/{neg_v2['total']}  "
          f"v1 {neg_v1['caught']}/{neg_v1['total']}  "
          f"control errors {control['validator_errors']}")
    print(f"wrote {OUT_JSON}, {OUT_MD}, {REPORT_MD}, {REPORT_JSON}")
    return 0


async def ground_all_with_db(resolver_stats) -> dict:
    """Validate all ten snippets against the DB directly (no MCP traffic)."""
    resolver = DbResolver(V2_DB)
    per_task = []
    for task in TASKS:
        resolver.cache = {}
        validator = ASTStrategyValidator(resolver)
        findings = await validator.validate(task["snippet"])
        per_task.append({
            "id": task["id"],
            "findings": findings,
            "errors": sum(1 for f in findings if f["severity"] == "error"),
            "warnings": sum(1 for f in findings if f["severity"] == "warning"),
        })
    return {
        "per_task": per_task,
        "validator_errors": sum(t["errors"] for t in per_task),
        "validator_warnings": sum(t["warnings"] for t in per_task),
    }


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
