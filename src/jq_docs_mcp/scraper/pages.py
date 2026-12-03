"""The 20 public, zero-login JoinQuant documentation pages covered by v2."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PageSpec:
    """Metadata for one public JoinQuant help page."""

    name: str
    namespace: str
    priority: int
    title: str

    @property
    def source_url(self) -> str:
        return f"https://www.joinquant.com/help/api/help?name={self.name}"


# Priorities are only tie-breakers.  Field-level merging still prefers the
# richest copy, so a lower-priority page can contribute a better example,
# parameter table, warning, or description.
PAGE_SPECS: tuple[PageSpec, ...] = (
    PageSpec("api", "core", 100, "平台策略 API"),
    PageSpec("JQDatadoc", "jqdata", 96, "Python 版 API（新版全量）"),
    PageSpec("JQData", "jqdata", 92, "JQData 本地数据说明书"),
    PageSpec("stock", "stock", 88, "股票数据"),
    PageSpec("fund", "fund", 80, "场内基金数据"),
    PageSpec("OTCfund", "fund", 80, "公募/场外基金数据"),
    PageSpec("future", "future", 80, "期货数据"),
    PageSpec("option", "option", 80, "期权数据"),
    PageSpec("bond", "bond", 80, "债券数据"),
    PageSpec("index", "index", 80, "指数数据"),
    PageSpec("factor", "factor", 84, "因子分析"),
    PageSpec("factor_values", "factor", 86, "因子库"),
    PageSpec("technicalanalysis", "technical_analysis", 90, "技术分析指标"),
    PageSpec("Alpha101", "alpha101", 90, "WorldQuant 101 Alphas"),
    PageSpec("Alpha191", "alpha191", 90, "短周期 191 Alphas"),
    PageSpec("macroData", "macro", 84, "宏观经济数据"),
    PageSpec("plateData", "plate", 78, "行业概念数据"),
    PageSpec("optimizer", "optimizer", 86, "投资组合优化"),
    PageSpec("Public", "public", 70, "新闻联播文本数据"),
    PageSpec("jqdatasdkapi", "jqdata", 68, "数据清单与更新频率"),
)

PAGES: tuple[str, ...] = tuple(spec.name for spec in PAGE_SPECS)
PAGE_BY_NAME: dict[str, PageSpec] = {spec.name: spec for spec in PAGE_SPECS}
# JoinQuant page names are case-insensitive; keep a lookup that reflects that.
PAGE_BY_LOWER: dict[str, PageSpec] = {spec.name.lower(): spec for spec in PAGE_SPECS}

# These four pages document substantially the same platform/JQData API surface.
# Their copies of a function are merged into one canonical row.  Asset-specific
# pages intentionally retain their own namespace because details such as fields,
# availability, and return values differ by asset class.
SHARED_CORE_PAGES = frozenset({"api", "JQDatadoc", "JQData", "stock"})


def get_page_spec(name: str) -> PageSpec:
    """Return the canonical page spec for a case-insensitive JoinQuant page name."""
    try:
        return PAGE_BY_LOWER[name.lower()]
    except KeyError as exc:
        raise KeyError(f"unknown JoinQuant documentation page: {name!r}") from exc
