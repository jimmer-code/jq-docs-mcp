"""Hybrid HTML + residual-Markdown parser for JoinQuant public docs.

The upstream ``getContent`` payload is deliberately not a browser-rendered DOM:
some pages are already structured HTML, while ``api``, ``stock``, ``JQData`` and
``optimizer`` still contain Markdown inside ``article`` elements.  This parser
therefore uses two complementary extraction paths and never assumes that labels
are only ``<h5>`` or only ``<p><strong>…</strong></p>``.
"""

from __future__ import annotations

import copy
import keyword
import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Sequence

from bs4 import BeautifulSoup, NavigableString, Tag

from .pages import SHARED_CORE_PAGES, PageSpec

# ---------------------------------------------------------------------------
# Data model


@dataclass(slots=True)
class ParamDoc:
    param_name: str
    param_type: str | None = None
    default_value: str | None = None
    is_required: int = 1
    description: str = ""
    position: int = 0


@dataclass(slots=True)
class WarningDoc:
    category: str
    content: str


@dataclass(slots=True)
class FunctionDoc:
    function_name: str
    namespace: str
    page_name: str
    priority: int
    section: str
    chinese_name: str = ""
    call_signature: str | None = None
    description: str = ""
    return_type: str | None = None
    example_code: str | None = None
    source_url: str = ""
    anchor: str | None = None
    params: list[ParamDoc] = field(default_factory=list)
    warnings: list[WarningDoc] = field(default_factory=list)

    @property
    def doc_id(self) -> str:
        return f"{self.namespace}.{self.function_name}"


@dataclass(slots=True)
class ObjectAttrDoc:
    attr_name: str
    attr_type: str | None = None
    description: str = ""


@dataclass(slots=True)
class ObjectDoc:
    object_name: str
    chinese_name: str
    section: str
    description: str
    source_url: str
    anchor: str | None
    attrs: list[ObjectAttrDoc] = field(default_factory=list)


@dataclass(slots=True)
class TableColumnDoc:
    column_name: str
    column_type: str | None = None
    meaning: str = ""
    description: str = ""


@dataclass(slots=True)
class TableDoc:
    table_name: str
    module: str
    chinese_name: str
    section: str
    description: str
    query_example: str | None
    source_url: str
    anchor: str | None
    columns: list[TableColumnDoc] = field(default_factory=list)


@dataclass(slots=True)
class ParsedPage:
    spec: PageSpec
    functions: list[FunctionDoc] = field(default_factory=list)
    objects: list[ObjectDoc] = field(default_factory=list)
    tables: list[TableDoc] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Constants and small text helpers

ASCII_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
CALL_START_RE = re.compile(
    r"^\s*(?:def\s+)?((?:[A-Za-z_][A-Za-z0-9_]*\.)*([A-Za-z_][A-Za-z0-9_]*))\s*\("
)
TABLE_NAME_RE = re.compile(r"表名\s*[:：]\s*([A-Za-z_][A-Za-z0-9_]*)")
QUALIFIED_TABLE_RE = re.compile(r"\b(?:finance|opt|bond|macro)\.([A-Z][A-Z0-9_]{2,})\b")
UPPER_TABLE_RE = re.compile(
    r"\b((?:STK|FUT|FUND|OPT|BOND|CONBOND|REPO|FINANCE|CCTV|SW[123]?|MAC)_[A-Z0-9_]{2,})\b"
)
CORE_TABLE_RE = re.compile(r"\b(valuation|balance|income|cash_flow|indicator)\b")

BAD_FUNCTION_NAMES = {
    "api",
    "auth",
    "calc",
    "df",
    "filter",
    "from",
    "g",
    "head",
    "import",
    "info",
    "jqlib",
    "len",
    "limit",
    "list",
    "log",
    "print",
    "q",
    "query",
    "self",
    "type",
}

# Explicit artifacts seen in the legacy database.  The prefix stripping below
# prevents them from being produced again; the audit also checks them directly.
LEGACY_ARTIFACT_NAMES = {
    "definitialize",
    "defhandle_data",
    "defon_strategy_end",
    "classOrderStatus",
    "classMarketOrderStyle",
    "classMA5",
    "classROATTM",
}

MARKER_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:\*\*|__)?\s*"
    r"(参数|输入|返回|返回值|返回结果|返回结果类型|输出|示例|代码示例|注意|提示|警告|备注|调用方法|字段设计|字段信息)"
    r"\s*(?:\*\*|__)?\s*[:：]?\s*$"
)
STOP_MARKER_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:\*\*|__)?\s*"
    r"(参数|输入|返回|返回值|返回结果|返回结果类型|输出|示例|代码示例|注意|提示|警告|调用方法|字段设计|字段信息)"
    r"\s*(?:\*\*|__)?\s*[:：]?\s*.*$"
)
WARN_START_RE = re.compile(r"^\s*(?:[-*+]\s*)?(?:\*\*)?(注意|提示|警告)(?:\*\*)?\s*[:：]?\s*(.*)$")

NAME_HEADS = {"列名", "字段名称", "字段名", "字段", "名称", "参数名称", "行业代码", "概念代码"}
MEANING_HEADS = {"列的含义", "中文名称", "名称", "含义", "说明", "描述", "行业名称", "概念名称"}
TYPE_HEADS = {"字段类型", "类型"}
DESC_HEADS = {"解释", "备注/示例", "注释", "备注", "示例", "公式", "说明", "描述", "含义"}
UNIT_HEADS = {"单位"}

CORE_OBJECTS = {
    "Context",
    "Portfolio",
    "SubPortfolio",
    "Position",
    "Order",
    "Trade",
    "SecurityUnitData",
    "OrderStatus",
}
OPTIONAL_OBJECTS = {"g", "OrderStyle"}

RUN_PARAM_ALLOW = {
    "run_daily": {"func", "time", "reference_security"},
    "run_weekly": {"func", "weekday", "time", "reference_security", "force"},
    "run_monthly": {"func", "monthday", "time", "reference_security", "force"},
}


def norm_space(text: str | None) -> str:
    return re.sub(r"[\s\u00a0\u200b]+", " ", text or "").strip()


def clean_lines(text: str | None) -> list[str]:
    return [line.rstrip() for line in (text or "").replace("\u00a0", " ").splitlines()]


def strip_markdown(text: str) -> str:
    out = text.replace("**", "").replace("__", "").replace("`", "")
    out = re.sub(r"^[-*+\s]+", "", out)
    return out.strip()


def source_url(page_name: str) -> str:
    return f"https://www.joinquant.com/help/api/help?name={page_name}"


def normalize_anchor(page_name: str, raw_anchor: str | None) -> str | None:
    anchor = (raw_anchor or "").strip().lstrip("#")
    if not anchor:
        return None
    anchor = anchor.replace("♠", "").strip()
    if anchor.startswith(f"{page_name}:"):
        return anchor
    return f"{page_name}:{anchor}"


def is_valid_function_name(name: str, *, page_name: str | None = None) -> bool:
    """Return True only for clean ASCII Python identifiers that can be APIs."""
    if not name or not ASCII_IDENT_RE.fullmatch(name):
        return False
    if keyword.iskeyword(name) or name in BAD_FUNCTION_NAMES or name in LEGACY_ARTIFACT_NAMES:
        return False
    if name.startswith("_") or len(name) > 80 or name in {"alpha"}:
        return False
    if re.match(r"^(?:STK|FUT|FUND|OPT|BOND|CONBOND|REPO|FINANCE|CCTV|SW[123]?|MAC)_", name):
        return False
    # UpperCamelCase / ALL-CAPS names on ordinary pages are object classes or
    # tables.  Technical-analysis indicators are legitimately uppercase.
    if name[0].isupper() and page_name != "technicalanalysis":
        return False
    return True


def split_label_names(raw_label: str) -> list[str]:
    """Split labels such as ``run_daily/run_weekly/run_monthly``."""
    raw = norm_space(raw_label).replace("♠", "")
    raw = re.sub(r"[（(][^）)]*[）)]", "", raw).strip()
    # Drop trailing Chinese notes but keep a leading identifier surface.
    if "/" in raw:
        candidates = [part.strip() for part in raw.split("/")]
    else:
        candidates = [raw.split()[0] if raw.split() else ""]
    out: list[str] = []
    for part in candidates:
        part = part.strip().strip(",，;；")
        part = re.sub(r"等$", "", part).strip()
        if ASCII_IDENT_RE.fullmatch(part) and part not in out:
            out.append(part)
    return out


def element_text_without_pre(element: Tag) -> str:
    """Text of a BS element with every <pre> removed, preserving other newlines."""
    clone = BeautifulSoup(str(element), "html.parser")
    for pre in clone.find_all("pre"):
        pre.decompose()
    return clone.get_text("\n", strip=False)


def collect_pres(nodes: Iterable[object]) -> list[Tag]:
    pres: list[Tag] = []
    for node in nodes:
        if not isinstance(node, Tag):
            continue
        if node.name == "pre":
            pres.append(node)
        else:
            pres.extend(node.find_all("pre"))
    return pres


# ---------------------------------------------------------------------------
# Signatures and parameter defaults


def _scan_paren_delta(text: str) -> int:
    depth = 0
    quote: str | None = None
    escaped = False
    for ch in text:
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in {"'", '"'}:
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
    return depth


def _balanced_call(lines: Sequence[str], start: int, max_lines: int = 10) -> str | None:
    first = lines[start].strip()
    if "(" not in first:
        return None
    chunks = [first]
    depth = _scan_paren_delta(first)
    idx = start + 1
    while depth > 0 and idx < len(lines) and idx <= start + max_lines:
        nxt = lines[idx].strip()
        chunks.append(nxt)
        depth += _scan_paren_delta(nxt)
        idx += 1
    joined = " ".join(chunk for chunk in chunks if chunk)
    if depth > 0:
        return None
    # Trim anything after the closing parenthesis that balances the first one.
    pos = joined.find("(")
    depth = 0
    quote: str | None = None
    escaped = False
    end = len(joined)
    for i in range(pos, len(joined)):
        ch = joined[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in {"'", '"'}:
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    return re.sub(r"\s+", " ", joined[:end]).strip()


def split_top_level_commas(inner: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    quote: str | None = None
    escaped = False
    for ch in inner:
        if quote:
            cur.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in {"'", '"'}:
            quote = ch
            cur.append(ch)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur and "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def signature_params(signature: str | None) -> list[tuple[str, str | None]]:
    """Return ``[(name, default)]`` using a quote-aware balanced-paren parser."""
    if not signature or "(" not in signature or ")" not in signature:
        return []
    inner = signature[signature.find("(") + 1 : signature.rfind(")")]
    out: list[tuple[str, str | None]] = []
    for part in split_top_level_commas(inner):
        part = part.strip()
        if not part or part.startswith(("*", "/")):
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?:=\s*(.+))?$", part, re.S)
        if not match:
            continue
        default = match.group(2)
        default = re.sub(r"\s+", " ", default).strip() if default is not None else None
        out.append((match.group(1), default))
    return out


def looks_like_signature(call: str) -> bool:
    """Distinguish a declaration-like signature from a concrete example call."""
    if not call or "(" not in call or ")" not in call:
        return False
    inner = call[call.find("(") + 1 : call.rfind(")")].strip()
    if not inner:
        return True
    parts = split_top_level_commas(inner)
    if not parts:
        return False
    positional = 0
    for part in parts:
        if not part or part.startswith(("*", "/")):
            continue
        if "=" in part:
            key = part.split("=", 1)[0].strip()
            if not ASCII_IDENT_RE.fullmatch(key):
                return False
            continue
        positional += 1
        cleaned = part.strip()
        # Positional concrete literals are almost always examples, not a
        # declaration.  Bare identifiers are the normal signature form.
        if not ASCII_IDENT_RE.fullmatch(cleaned):
            return False
    return True


def extract_signature_from_text(text: str, name: str) -> str | None:
    """Extract a balanced signature for ``name`` from mixed text."""
    lines = clean_lines(text)
    pattern = re.compile(
        rf"^\s*(?:def\s+)?(?:[A-Za-z_][A-Za-z0-9_]*\.)*{re.escape(name)}\s*\("
    )
    for idx, line in enumerate(lines):
        if not pattern.search(line):
            continue
        call = _balanced_call(lines, idx)
        if call and looks_like_signature(call):
            call = re.sub(r"^\s*def\s+", "", call).strip()
            return call
    return None


def extract_signature_candidates(text: str, *, page_name: str) -> list[tuple[str, str]]:
    """Find declaration-like function calls in a block, in document order."""
    lines = clean_lines(text)
    found: list[tuple[str, str]] = []
    seen_positions: set[int] = set()
    for idx, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line or line.startswith(("#", ">>>", "...", "print", "log.", "return ", "def ")):
            continue
        # Skip assignments and output prefixes; signatures are bare calls.
        before_paren = line.split("(", 1)[0]
        if "=" in before_paren or before_paren.endswith((".", ",", ":")):
            continue
        match = CALL_START_RE.match(line)
        if not match:
            continue
        bare_name = match.group(2)
        if not is_valid_function_name(bare_name, page_name=page_name):
            continue
        call = _balanced_call(lines, idx)
        if not call or not looks_like_signature(call):
            continue
        call = re.sub(r"^\s*def\s+", "", call).strip()
        key = len(found)
        if key not in seen_positions:
            found.append((bare_name, call))
            seen_positions.add(key)
    return found


# ---------------------------------------------------------------------------
# Parameters, warnings, examples, and descriptions


def _marker_label(line: str) -> str | None:
    cleaned = strip_markdown(line).rstrip("：:").strip()
    aliases = {
        "参数": "参数",
        "输入": "输入",
        "返回": "返回",
        "返回值": "返回",
        "返回结果": "返回",
        "返回结果类型": "返回",
        "输出": "输出",
        "示例": "示例",
        "代码示例": "示例",
        "注意": "注意",
        "提示": "提示",
        "警告": "警告",
        "调用方法": "调用方法",
    }
    return aliases.get(cleaned)


def _valid_param_names(raw: str) -> list[str]:
    cleaned = strip_markdown(raw).strip().strip("'\"")
    cleaned = cleaned.split("=", 1)[0].strip()
    if not cleaned:
        return []
    parts = re.split(r"[/、]", cleaned) if ("/" in cleaned or "、" in cleaned) else [cleaned]
    out: list[str] = []
    for part in parts:
        part = part.strip()
        if (
            ASCII_IDENT_RE.fullmatch(part)
            and len(part) <= 40
            and not keyword.iskeyword(part)
            and part.lower() not in {"none", "true", "false", "nan"}
        ):
            out.append(part)
    return out


def infer_param_type(description: str) -> str | None:
    desc = description.lower()
    checks = [
        (("bool", "布尔"), "bool"),
        (("datetime.datetime",), "datetime.datetime"),
        (("datetime.date",), "datetime.date"),
        (("dataframe",), "pandas.DataFrame"),
        (("series",), "pandas.Series"),
        (("query对象", "sqlalchemy"), "sqlalchemy.Query"),
        (("list", "列表", "数组", "股票代码列表", "标的列表"), "list"),
        (("dict", "字典"), "dict"),
        (("int", "整数"), "int"),
        (("float", "浮点"), "float"),
        (("字符串", "string", "str"), "str"),
    ]
    for needles, typ in checks:
        if any(needle in desc for needle in needles):
            return typ
    return None


def parse_param_lines(text: str) -> list[ParamDoc]:
    """Parse residual-Markdown bullets and pipe tables under 参数/输入 labels."""
    lines = clean_lines(text)
    out: list[ParamDoc] = []
    in_params = False
    table_mode = False
    position = 0

    def add(raw_name: str, desc: str) -> None:
        nonlocal position
        for name in _valid_param_names(raw_name):
            if name not in {p.param_name for p in out}:
                out.append(
                    ParamDoc(
                        param_name=name,
                        param_type=infer_param_type(desc),
                        description=norm_space(desc)[:1200],
                        position=position,
                    )
                )
                position += 1

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        label = _marker_label(line)
        if label in {"参数", "输入"}:
            in_params = True
            table_mode = False
            continue
        if label and label not in {"参数", "输入", "调用方法"}:
            if in_params:
                break
            continue
        if not in_params:
            continue

        # Pipe-table rows.  JoinQuant often omits the outer pipes:
        #   参数|解释
        #   ---|---
        #   func|...
        cells: list[str] | None = None
        if "|" in line:
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if all(re.fullmatch(r"[-: ]*", cell or "-") for cell in cells):
                table_mode = True
                continue
            if cells and strip_markdown(cells[0]).rstrip("：:") in {"参数", "参数名称"}:
                table_mode = True
                continue
        if cells and len(cells) >= 2:
            first = strip_markdown(cells[0])
            if _valid_param_names(first):
                desc = " ".join(cell for cell in cells[1:] if cell and not re.fullmatch(r"[-: ]+", cell))
                add(first, desc)
                continue

        bullet = re.match(r"^[-*+]\s+(.*)$", line) or re.match(r"^\d+[.)]\s+(.*)$", line)
        body = bullet.group(1).strip() if bullet else line
        body = re.sub(r"^\*\*(.+?)\*\*", r"\1", body).strip()
        if body.startswith(("注意", "提示", "警告")):
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_./、]*)\s*[:：]\s*(.*)$", body)
        if match:
            add(match.group(1), match.group(2))
    return out


def _row_cells(row: Tag) -> list[str]:
    cells = row.find_all(["td", "th"], recursive=False)
    if not cells:
        cells = row.find_all(["td", "th"])
    return [norm_space(cell.get_text(" ", strip=True)) for cell in cells]


def parse_param_tables(nodes_or_element: Iterable[object] | Tag) -> list[ParamDoc]:
    """Parse HTML parameter tables with 参数/参数名称 in the header."""
    if isinstance(nodes_or_element, Tag):
        tables = nodes_or_element.find_all("table")
    else:
        tables: list[Tag] = []
        for node in nodes_or_element:
            if not isinstance(node, Tag):
                continue
            if node.name == "table":
                tables.append(node)
            else:
                tables.extend(node.find_all("table"))
    out: list[ParamDoc] = []
    position = 0
    for table in tables:
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        header = _row_cells(rows[0])
        normalized = [cell.replace("*", "").strip() for cell in header]
        name_idx = next(
            (i for i, cell in enumerate(normalized) if cell in {"参数", "参数名称", "参数名"}),
            None,
        )
        if name_idx is None:
            continue
        desc_idx = next(
            (i for i, cell in enumerate(normalized) if i != name_idx and cell in {"参数说明", "备注", "说明", "含义", "解释"}),
            None,
        )
        type_idx = next((i for i, cell in enumerate(normalized) if "类型" in cell), None)
        default_idx = next((i for i, cell in enumerate(normalized) if "默认" in cell), None)
        for row in rows[1:]:
            cells = _row_cells(row)
            if len(cells) <= name_idx:
                continue
            names = _valid_param_names(cells[name_idx])
            if not names:
                continue
            desc = cells[desc_idx] if desc_idx is not None and desc_idx < len(cells) else ""
            extra = [
                cell
                for i, cell in enumerate(cells)
                if i not in {name_idx, desc_idx, type_idx, default_idx} and cell
            ]
            if extra and not desc:
                desc = " ".join(extra)
            default = cells[default_idx] if default_idx is not None and default_idx < len(cells) else None
            if default and default in {"无默认值，必填项", "必填", "必填项", "无"}:
                default = None
            typ = cells[type_idx] if type_idx is not None and type_idx < len(cells) else None
            for name in names:
                if name in {p.param_name for p in out}:
                    continue
                out.append(
                    ParamDoc(
                        param_name=name,
                        param_type=typ or infer_param_type(desc),
                        default_value=default,
                        description=norm_space(desc)[:1200],
                        position=position,
                    )
                )
                position += 1
    return out


def merge_param_sources(
    signature: str | None,
    documented: Sequence[ParamDoc],
    *,
    function_name: str,
) -> list[ParamDoc]:
    """Merge documented semantics with exact defaults from the signature."""
    merged: dict[str, ParamDoc] = {}
    order: list[str] = []

    def add_or_update(param: ParamDoc) -> None:
        if param.param_name not in merged:
            merged[param.param_name] = copy.copy(param)
            order.append(param.param_name)
            return
        cur = merged[param.param_name]
        if len(param.description) > len(cur.description):
            cur.description = param.description
        if not cur.param_type and param.param_type:
            cur.param_type = param.param_type
        if cur.default_value is None and param.default_value is not None:
            cur.default_value = param.default_value
        cur.position = min(cur.position, param.position)

    for idx, param in enumerate(documented):
        cleaned = copy.copy(param)
        cleaned.position = idx if param.position is None else param.position
        add_or_update(cleaned)

    for idx, (name, default) in enumerate(signature_params(signature)):
        add_or_update(ParamDoc(param_name=name, default_value=default, position=idx))

    allow = RUN_PARAM_ALLOW.get(function_name)
    result: list[ParamDoc] = []
    for name in order:
        if allow is not None and name not in allow:
            continue
        param = merged[name]
        desc_l = param.description.lower()
        explicitly_required = any(x in param.description for x in ("必选", "必填", "必须传入"))
        explicitly_optional = any(x in param.description for x in ("可选", "默认为", "默认值"))
        param.is_required = 0 if (param.default_value is not None or (explicitly_optional and not explicitly_required)) else 1
        if not param.param_type:
            param.param_type = infer_param_type(param.description)
        param.position = len(result)
        result.append(param)
    return result


def classify_warning(text: str) -> str:
    lower = text.lower()
    if "未来函数" in text or "未来数据" in text:
        return "future_function"
    if "废弃" in text or "deprecated" in lower or "不再维护" in text or "不建议使用" in text:
        return "deprecated"
    if any(k in text for k in ("回测", "模拟", "研究环境", "jqdatasdk", "本地数据", "策略环境")) and any(
        k in text for k in ("不支持", "差异", "只能", "专用", "无法", "不同")
    ):
        return "engine_diff"
    if any(k in text for k in ("日期", "当天", "当日", "收盘后", "盘前", "盘后", "statdate", "end_date", "start_date")):
        return "date_boundary"
    if any(k in text for k in ("停牌", "退市", "上市前", "涨停", "跌停", "st股", "is_st")):
        return "market_status"
    if any(k in text for k in ("上限", "最多", "最大", "限制", "条数", "5000", "4000", "3000", "20万", "流量")):
        return "limit"
    return "general"


def extract_warnings(text: str, *, max_len: int = 1400) -> list[WarningDoc]:
    """Extract all visible 注意/提示/警告 blocks from mixed Markdown/HTML text."""
    lines = clean_lines(text)
    warnings: list[str] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        match = WARN_START_RE.match(line) if line else None
        if not match:
            idx += 1
            continue
        first_body = match.group(2).strip()
        # Bare labels collect the following prose; inline warnings keep their first line.
        body_lines: list[str] = []
        if first_body:
            body_lines.append(f"{match.group(1)}：{first_body}" if "：" not in first_body[:2] else first_body)
        idx += 1
        collected = 0
        while idx < len(lines) and collected < 10:
            nxt = lines[idx].strip()
            if nxt and STOP_MARKER_RE.match(nxt) and not WARN_START_RE.match(nxt):
                break
            if nxt:
                # A new warning starts a separate block.
                if WARN_START_RE.match(nxt) and body_lines:
                    idx -= 1
                    break
                body_lines.append(nxt)
                collected += 1
            elif body_lines:
                break
            idx += 1
        content = "\n".join(body_lines).strip()
        content = re.sub(r"\n{3,}", "\n\n", content)
        if content and content not in {"注意", "提示", "警告"} and len(content) >= 6:
            warnings.append(content[:max_len])
        idx += 1

    # Important inline caveats are often prose rather than labelled blocks.
    for line in lines:
        stripped = line.strip()
        if len(stripped) < 8:
            continue
        if "未来函数" in stripped or "已废弃" in stripped or "不再维护" in stripped:
            warnings.append(stripped[:600])

    seen: set[str] = set()
    out: list[WarningDoc] = []
    for warning in warnings:
        warning = strip_markdown(warning) if warning.startswith("**") else warning
        key = re.sub(r"\s+", "", warning)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(WarningDoc(category=classify_warning(warning), content=warning))
    return out


def extract_return_type(text: str) -> str | None:
    lines = clean_lines(text)
    capture = False
    collected: list[str] = []
    for raw in lines:
        line = raw.strip()
        label = _marker_label(line)
        if label == "返回":
            capture = True
            continue
        if capture:
            if label in {"参数", "输入", "示例", "注意", "提示", "警告", "输出"}:
                break
            if line:
                collected.append(strip_markdown(line))
            if len("\n".join(collected)) > 500:
                break
    result = "\n".join(collected).strip()
    return result[:600] if result else None


def extract_description(text: str, signature: str | None = None) -> str:
    """Extract the prose before structural labels, skipping code and labels."""
    if signature:
        text = text.replace(signature, "", 1)
    lines = clean_lines(text)
    out: list[str] = []
    started = False
    for raw in lines:
        line = raw.strip()
        if not line:
            if started and out and out[-1] != "":
                out.append("")
            continue
        label = _marker_label(line)
        if label in {"参数", "输入", "返回", "输出", "示例", "注意", "提示", "警告"}:
            break
        if label == "调用方法" or line in {"描述", "方法", "API"}:
            continue
        # Remove list bullets that merely enumerate multi-function names.
        if re.fullmatch(r"[-*+]\s*(?:run_daily|run_weekly|run_monthly)\s*", line):
            continue
        # Markdown emphasis/environment labels are metadata, not a description.
        if strip_markdown(line) in {"回测环境/模拟专用API", "本地数据专用API"}:
            continue
        if line.startswith(("```", "def ", "import ", "from ")):
            continue
        out.append(line)
        started = True
        if len("\n".join(out)) > 3000:
            break
    result = "\n".join(out).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result[:3000]


def extract_alpha_description(text: str) -> str:
    """Alpha pages carry their meaning in 输入/输出/因子公式 bullets."""
    lines = [line.strip() for line in clean_lines(text) if line.strip()]
    useful: list[str] = []
    capture = False
    for line in lines:
        cleaned = strip_markdown(line)
        if cleaned.startswith(("输出", "因子公式")):
            capture = True
        if capture and not cleaned.startswith(("输入", "参数")):
            useful.append(cleaned)
    return "\n".join(useful)[:1600]


def _pre_is_only_signature(pre_text: str, signature: str | None) -> bool:
    if not signature:
        return False
    normalized_pre = re.sub(r"\s+", " ", pre_text).strip()
    normalized_sig = re.sub(r"\s+", " ", signature).strip()
    return normalized_pre == normalized_sig or normalized_pre == normalized_sig + " "


def extract_example_from_pres(
    pres: Sequence[Tag],
    *,
    signature: str | None,
    function_name: str,
) -> str | None:
    best: tuple[int, int, str] | None = None
    for idx, pre in enumerate(pres):
        text = pre.get_text("\n", strip=False).strip("\n")
        if not text.strip() or _pre_is_only_signature(text, signature):
            continue
        norm = re.sub(r"\s+", " ", text).strip()
        if signature and norm == re.sub(r"\s+", " ", signature).strip():
            continue
        score = 0
        # Strong signal: a nearby label explicitly says 示例/代码示例.
        probe = pre
        for _ in range(4):
            probe = probe.previous_element  # type: ignore[assignment]
            if probe is None:
                break
            probe_text = probe if isinstance(probe, NavigableString) else probe.get_text(" ", strip=True)
            if "示例" in str(probe_text)[:80]:
                score += 100
                break
        if function_name in text:
            score += 15
        if signature and text.strip().startswith(signature.strip()):
            score -= 80
        if re.match(r"^(?:def\s+)?[A-Za-z_][\w.]*\s*\(", text.strip()) and len(text.strip()) < 260:
            score -= 60
        if len(text) < 12:
            score -= 20
        candidate = (score, len(text), text[:16000])
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    if best is None or best[0] < -20:
        return None
    return best[2].strip()


# ---------------------------------------------------------------------------
# Heading context and provenance


def heading_context(element: Tag) -> tuple[str, str | None, str | None]:
    """Return ``(section path, nearest explicit id, nearest heading title)``."""
    previous = list(element.find_all_previous(["h2", "h3", "h4"]))
    stack: list[tuple[int, str, str | None]] = []
    for heading in reversed(previous):
        try:
            level = int(heading.name[1])
        except Exception:
            continue
        title = norm_space(heading.get_text(" ", strip=True)).replace("♠", "").strip()
        if not title:
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title, heading.get("id")))
    section = " > ".join(item[1] for item in stack)
    explicit_id = None
    leaf_title = None
    if stack:
        leaf_title = stack[-1][1]
        for _level, _title, hid in reversed(stack):
            if hid:
                explicit_id = hid
                break
    return section, explicit_id, leaf_title


def anchor_for(element: Tag, page_name: str, label: Tag | None = None) -> str | None:
    if label is not None:
        span = label.find("span", id=True)
        if span and span.get("id"):
            return normalize_anchor(page_name, span.get("id"))
    _section, explicit_id, leaf_title = heading_context(element)
    return normalize_anchor(page_name, explicit_id or leaf_title)


# ---------------------------------------------------------------------------
# Strategy object extraction


def _object_name_from_label(raw: str) -> str | None:
    cleaned = norm_space(raw).replace("♠", "").strip()
    cleaned = re.sub(r"对象$", "", cleaned).strip()
    if cleaned in CORE_OBJECTS or cleaned in OPTIONAL_OBJECTS:
        return cleaned
    return None


def _parse_object_attrs(text: str, object_name: str) -> list[ObjectAttrDoc]:
    attrs: list[ObjectAttrDoc] = []
    seen: set[str] = set()

    def add(name: str, desc: str, typ: str | None = None) -> None:
        name = name.strip().strip("`").rstrip("()")
        if not ASCII_IDENT_RE.fullmatch(name) or name in seen or len(name) > 60:
            return
        seen.add(name)
        attrs.append(ObjectAttrDoc(attr_name=name, attr_type=typ, description=norm_space(desc)[:1000]))

    last_comment = ""
    in_enum = False
    for raw in clean_lines(text):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if object_name == "OrderStatus":
            if re.match(r"^class\s+OrderStatus", stripped):
                in_enum = True
                continue
            if in_enum:
                if stripped.startswith("def ") or stripped.startswith("**"):
                    in_enum = False
                elif stripped.startswith("#"):
                    last_comment = stripped.lstrip("# ")
                    continue
                else:
                    match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^#\n]+)", stripped)
                    if match:
                        add(match.group(1), last_comment, "OrderStatus")
                        last_comment = ""
                        continue
        bullet = re.match(r"^[-*+]\s+(.*)$", stripped)
        if not bullet:
            continue
        body = bullet.group(1).strip()
        body = body.replace("~~", "").strip()
        body = re.sub(r"^`([^`]+)`", r"\1", body)
        # Normal form: ``- attr: description``.  Full-width colon included.
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*(?:\([^)]*\))?)\s*[:：#]\s*(.*)$", body)
        if match:
            add(match.group(1), match.group(2))
            continue
        # Position/Portfolio occasionally use ``- attr 是…`` without a colon.
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s+(?=(?:是|为|当|只在|表示))(.+)$", body)
        if match:
            add(match.group(1), match.group(2))
    return attrs


def _object_description(text: str) -> str:
    out: list[str] = []
    for raw in clean_lines(text):
        line = raw.strip()
        if not line:
            if out:
                break
            continue
        if line.startswith(("- ", "class ", "def ", "print(", "**示例")):
            break
        if re.match(r"^\**\s*(基本属性|额外的属性|示例|注意)", line):
            break
        out.append(line)
        if len(" ".join(out)) > 800:
            break
    return norm_space(" ".join(out))[:1000]


def parse_objects(soup: BeautifulSoup, spec: PageSpec) -> list[ObjectDoc]:
    objects: dict[str, ObjectDoc] = {}
    if spec.name != "api":
        return []
    for group in soup.select("div.group"):
        labels = group.find_all("label", recursive=False)
        if not labels:
            continue
        object_name = _object_name_from_label(labels[0].get_text(" ", strip=True))
        if not object_name:
            continue
        article = group.find("article") or group
        text = article.get_text("\n", strip=False)
        section, _explicit, _leaf = heading_context(group)
        chinese = norm_space(labels[1].get_text(" ", strip=True)) if len(labels) > 1 else ""
        obj = ObjectDoc(
            object_name=object_name,
            chinese_name=chinese,
            section=section,
            description=_object_description(text),
            source_url=source_url(spec.name),
            anchor=anchor_for(group, spec.name, labels[0]),
            attrs=_parse_object_attrs(text, object_name),
        )
        if object_name not in objects:
            objects[object_name] = obj
        else:
            objects[object_name] = merge_object_docs(objects[object_name], obj)
    return list(objects.values())


def merge_object_docs(a: ObjectDoc, b: ObjectDoc) -> ObjectDoc:
    best, other = (a, b) if (len(a.attrs), len(a.description)) >= (len(b.attrs), len(b.description)) else (b, a)
    merged = copy.deepcopy(best)
    if len(other.description) > len(merged.description):
        merged.description = other.description
    if not merged.chinese_name and other.chinese_name:
        merged.chinese_name = other.chinese_name
    attrs = {attr.attr_name: copy.copy(attr) for attr in merged.attrs}
    for attr in other.attrs:
        if attr.attr_name not in attrs:
            attrs[attr.attr_name] = copy.copy(attr)
        else:
            cur = attrs[attr.attr_name]
            if len(attr.description) > len(cur.description):
                cur.description = attr.description
            if not cur.attr_type and attr.attr_type:
                cur.attr_type = attr.attr_type
    merged.attrs = list(attrs.values())
    return merged


# ---------------------------------------------------------------------------
# Legacy div.group function extraction


def _make_function_doc(
    *,
    name: str,
    spec: PageSpec,
    element: Tag,
    text_for_semantics: str,
    full_text: str,
    signature: str,
    chinese_name: str,
    label: Tag | None,
    param_nodes: Iterable[object] | Tag,
    pres: Sequence[Tag],
) -> FunctionDoc:
    section, _explicit, _leaf = heading_context(element)
    documented = parse_param_lines(text_for_semantics) + parse_param_tables(param_nodes)
    params = merge_param_sources(signature, documented, function_name=name)
    description = extract_description(text_for_semantics, signature)
    if spec.name in {"Alpha101", "Alpha191"} and not description:
        description = extract_alpha_description(text_for_semantics)
    return FunctionDoc(
        function_name=name,
        namespace=spec.namespace,
        page_name=spec.name,
        priority=spec.priority,
        section=section,
        chinese_name=chinese_name,
        call_signature=signature,
        description=description,
        return_type=extract_return_type(text_for_semantics),
        example_code=extract_example_from_pres(pres, signature=signature, function_name=name),
        source_url=source_url(spec.name),
        anchor=anchor_for(element, spec.name, label),
        params=params,
        warnings=extract_warnings(full_text),
    )


def parse_group_functions(soup: BeautifulSoup, spec: PageSpec) -> list[FunctionDoc]:
    docs: list[FunctionDoc] = []
    for group in soup.select("div.group"):
        labels = group.find_all("label", recursive=False)
        if not labels:
            continue
        names = split_label_names(labels[0].get_text(" ", strip=True))
        names = [name for name in names if is_valid_function_name(name, page_name=spec.name)]
        if not names:
            continue
        article = group.find("article") or group
        full_text = article.get_text("\n", strip=False)
        no_pre_text = element_text_without_pre(article)
        chinese = norm_space(labels[1].get_text(" ", strip=True)) if len(labels) > 1 else ""
        signatures = {name: extract_signature_from_text(full_text, name) for name in names}
        signatures = {name: sig for name, sig in signatures.items() if sig}

        # set_option is documented as several key-specific articles whose labels
        # are option keys (``use_real_price``, ``avoid_future_data`` …).  The
        # callable itself is always set_option; keep one canonical row and let
        # the per-key articles enrich its description and warnings.
        if not signatures and names and re.search(r"\bset_option\s*\(", full_text):
            names = ["set_option"]
            signatures = {"set_option": "set_option(key, value)"}
        elif names == ["use_real_price"] and "set_option" in full_text:
            names = ["set_option"]
            signatures = {"set_option": "set_option(key, value)"}
        if not signatures:
            continue
        pres = article.find_all("pre")
        for name, signature in signatures.items():
            docs.append(
                _make_function_doc(
                    name=name,
                    spec=spec,
                    element=group,
                    text_for_semantics=no_pre_text,
                    full_text=full_text,
                    signature=signature,
                    chinese_name=chinese,
                    label=labels[0],
                    param_nodes=article,
                    pres=pres,
                )
            )
    return docs


# ---------------------------------------------------------------------------
# Heading-driven structural HTML extraction


def heading_segment_nodes(heading: Tag) -> list[object]:
    nodes: list[object] = []
    for sibling in heading.next_siblings:
        if isinstance(sibling, Tag) and sibling.name in {"h2", "h3", "h4"}:
            break
        nodes.append(sibling)
    return nodes


def nodes_text(nodes: Iterable[object]) -> str:
    chunks: list[str] = []
    for node in nodes:
        if isinstance(node, NavigableString):
            chunks.append(str(node))
        elif isinstance(node, Tag):
            chunks.append(node.get_text("\n", strip=False))
    return "\n".join(chunks)


def _nodes_text_without_pre(nodes: Iterable[object]) -> str:
    chunks: list[str] = []
    for node in nodes:
        if isinstance(node, NavigableString):
            chunks.append(str(node))
        elif isinstance(node, Tag):
            if node.name == "pre":
                continue
            chunks.append(element_text_without_pre(node))
    return "\n".join(chunks)


def _heading_function_name(heading_text: str, page_name: str) -> str | None:
    text = norm_space(heading_text)
    if page_name == "technicalanalysis":
        candidate = re.split(r"[-—－(（]", text, maxsplit=1)[0].strip()
        return candidate if is_valid_function_name(candidate, page_name=page_name) else None
    if page_name in {"Alpha101", "Alpha191"}:
        candidate = re.split(r"[-—－(（\s]", text, maxsplit=1)[0].strip()
        return candidate if re.fullmatch(r"alpha_\d{3}", candidate) else None
    match = CALL_START_RE.match(text)
    if match and is_valid_function_name(match.group(2), page_name=page_name):
        return match.group(2)
    return None


def parse_heading_functions(soup: BeautifulSoup, spec: PageSpec) -> list[FunctionDoc]:
    docs: list[FunctionDoc] = []
    for heading in soup.find_all(["h3", "h4"]):
        nodes = heading_segment_nodes(heading)
        if not nodes:
            continue
        full_text = nodes_text(nodes)
        if not full_text.strip():
            continue
        heading_text = norm_space(heading.get_text(" ", strip=True))
        preferred_name = _heading_function_name(heading_text, spec.name)
        candidates: list[tuple[str, str]] = []
        if preferred_name:
            sig = extract_signature_from_text(full_text, preferred_name)
            if sig:
                candidates.append((preferred_name, sig))
        if not candidates:
            candidates.extend(extract_signature_candidates(full_text, page_name=spec.name))
        if not candidates:
            continue
        name, signature = candidates[0]
        # Residual noise guard: a heading block that merely references an API in
        # a long example but never has 调用方法/参数/返回 is usually not a doc entry.
        semantic_markers = ("参数", "返回", "调用方法", "输入", "输出")
        if spec.name not in {"technicalanalysis", "Alpha101", "Alpha191", "macroData"} and not any(
            marker in full_text for marker in semantic_markers
        ):
            continue
        no_pre_text = _nodes_text_without_pre(nodes)
        pres = collect_pres(nodes)
        chinese = heading_text
        if preferred_name and chinese.startswith(preferred_name):
            chinese = re.split(r"[-—－]", chinese, maxsplit=1)[-1].strip() if "-" in chinese or "—" in chinese or "－" in chinese else ""
        docs.append(
            _make_function_doc(
                name=name,
                spec=spec,
                element=heading,
                text_for_semantics=no_pre_text,
                full_text=full_text,
                signature=signature,
                chinese_name=chinese,
                label=None,
                param_nodes=nodes,
                pres=pres,
            )
        )
    return docs


# ---------------------------------------------------------------------------
# Tables and columns


def _bounded_context_and_examples(table: Tag) -> tuple[str, list[str], Tag | None]:
    """Text and <pre> examples between the nearest heading and this table.

    This is deliberately bounded by the next/previous heading boundary.  It is
    the fix for the old ``find_next('table')`` runaway that copied CCTV_NEWS's
    schema into every MAC_* table.
    """
    boundary = table.find_previous(["h2", "h3", "h4"])
    if boundary is None:
        context = " ".join(norm_space(x.get_text(" ", strip=True)) for x in table.find_all_previous(limit=20))
        return context[:6000], [], None
    parts: list[str] = []
    examples: list[str] = []
    for element in boundary.next_elements:
        if element is table:
            break
        if isinstance(element, Tag) and element is not boundary and element.name in {"h2", "h3", "h4"}:
            break
        if isinstance(element, NavigableString):
            text = str(element).strip()
            if text:
                parts.append(text)
        elif isinstance(element, Tag) and element.name == "pre":
            pre_text = element.get_text("\n", strip=False).strip()
            if pre_text:
                examples.append(pre_text)
    return norm_space(" ".join(parts))[:9000], examples[-4:], boundary


def _nearest_heading_title(table: Tag) -> str:
    heading = table.find_previous(["h2", "h3", "h4"])
    return norm_space(heading.get_text(" ", strip=True)).replace("♠", "") if heading else ""


def _infer_plate_table_name(title: str) -> str | None:
    mapping = (
        ("证监会行业", "plate_zjw_industry"),
        ("聚宽一级行业", "plate_jq_l1_industry"),
        ("聚宽二级行业", "plate_jq_l2_industry"),
        ("申万一级行业", "plate_sw_l1_industry"),
        ("申万二级行业", "plate_sw_l2_industry"),
        ("申万三级行业", "plate_sw_l3_industry"),
        ("概念板块", "plate_concept"),
    )
    for needle, name in mapping:
        if needle in title:
            return name
    return None


def infer_table_name(context: str, *, page_name: str, heading_title: str) -> str | None:
    explicit = TABLE_NAME_RE.findall(context)
    if explicit:
        return explicit[-1]
    qualified = QUALIFIED_TABLE_RE.findall(context)
    if qualified:
        return qualified[-1]
    upper = UPPER_TABLE_RE.findall(context)
    if upper:
        return upper[-1]
    # The five fundamental tables are lowercase and appear in heading labels.
    core = CORE_TABLE_RE.findall(context)
    if core:
        # Avoid treating an incidental query example in a broad section as a
        # definition unless the local heading also names that table family.
        last = core[-1]
        if last in heading_title or page_name in {"stock", "JQDatadoc", "JQData"}:
            return last
    if page_name == "plateData":
        return _infer_plate_table_name(heading_title)
    return None


def table_module(table_name: str) -> str:
    if table_name in {"valuation", "balance", "income", "cash_flow", "indicator"}:
        return table_name
    if table_name.startswith("MAC_"):
        return "macro"
    if table_name.startswith(("OPT_",)):
        return "opt"
    if table_name.startswith(("BOND_", "CONBOND_", "REPO_")):
        return "bond"
    if table_name.startswith("FUND_"):
        return "fund"
    if table_name == "CCTV_NEWS":
        return "public"
    if table_name.startswith("plate_"):
        return "plate"
    if table_name.startswith(("STK_", "FUT_", "SW", "FINANCE_")):
        return "finance"
    return "general"


def _table_header_map(header: list[str]) -> tuple[int, int | None, int | None, int | None, int | None] | None:
    normalized = [cell.replace("*", "").strip() for cell in header]
    name_idx = next((i for i, cell in enumerate(normalized) if cell in NAME_HEADS), None)
    if name_idx is None:
        return None
    meaning_idx = next(
        (i for i, cell in enumerate(normalized) if i != name_idx and cell in MEANING_HEADS),
        None,
    )
    type_idx = next((i for i, cell in enumerate(normalized) if i != name_idx and cell in TYPE_HEADS), None)
    desc_idx = next(
        (i for i, cell in enumerate(normalized) if i not in {name_idx, meaning_idx, type_idx} and cell in DESC_HEADS),
        None,
    )
    unit_idx = next((i for i, cell in enumerate(normalized) if cell in UNIT_HEADS), None)
    return name_idx, meaning_idx, type_idx, desc_idx, unit_idx


def parse_table_columns(table: Tag) -> list[TableColumnDoc]:
    rows = table.find_all("tr")
    if len(rows) < 2:
        return []
    header = _row_cells(rows[0])
    mapping = _table_header_map(header)
    if mapping is None:
        return []
    name_idx, meaning_idx, type_idx, desc_idx, unit_idx = mapping
    columns: dict[str, TableColumnDoc] = {}
    for row in rows[1:]:
        cells = _row_cells(row)
        if len(cells) <= name_idx:
            continue
        column_name = cells[name_idx].strip().strip("`")
        if not ASCII_IDENT_RE.fullmatch(column_name) or len(column_name) > 90:
            continue
        meaning = cells[meaning_idx] if meaning_idx is not None and meaning_idx < len(cells) else ""
        ctype = cells[type_idx] if type_idx is not None and type_idx < len(cells) else None
        desc_parts: list[str] = []
        if desc_idx is not None and desc_idx < len(cells) and cells[desc_idx]:
            desc_parts.append(cells[desc_idx])
        if unit_idx is not None and unit_idx < len(cells) and cells[unit_idx]:
            desc_parts.append(f"单位: {cells[unit_idx]}")
        # Preserve any unmapped trailing explanatory cells without duplicating.
        mapped = {name_idx, meaning_idx, type_idx, desc_idx, unit_idx}
        extras = [cell for i, cell in enumerate(cells) if i not in mapped and cell]
        if extras and not desc_parts:
            desc_parts.append(" ".join(extras))
        candidate = TableColumnDoc(
            column_name=column_name,
            column_type=norm_space(ctype) if ctype else None,
            meaning=norm_space(meaning),
            description=norm_space(" ".join(desc_parts)),
        )
        if column_name not in columns:
            columns[column_name] = candidate
        else:
            cur = columns[column_name]
            if len(candidate.meaning) + len(candidate.description) > len(cur.meaning) + len(cur.description):
                columns[column_name] = candidate
    return list(columns.values())


def _canonical_query_example(table_name: str, module: str) -> str | None:
    if module == "macro":
        return f"from jqdata import macro\nq = query(macro.{table_name}).limit(10)\ndf = macro.run_query(q)"
    if module in {"finance", "fund", "bond", "opt", "public"}:
        return f"from jqdatasdk import finance\nq = query(finance.{table_name}).limit(10)\ndf = finance.run_query(q)"
    if module in {"valuation", "balance", "income", "cash_flow", "indicator"}:
        return f"q = query({table_name}).limit(10)\ndf = get_fundamentals(q)"
    return None


def parse_tables(soup: BeautifulSoup, spec: PageSpec) -> list[TableDoc]:
    tables: dict[str, TableDoc] = {}
    for table in soup.find_all("table"):
        columns = parse_table_columns(table)
        if not columns:
            continue
        context, examples, _boundary = _bounded_context_and_examples(table)
        heading_title = _nearest_heading_title(table)
        table_name = infer_table_name(context, page_name=spec.name, heading_title=heading_title)
        if not table_name:
            continue
        section, _explicit, _leaf = heading_context(table)
        module = table_module(table_name)
        query_example = None
        for example in reversed(examples):
            if table_name in example or "run_query" in example or "get_fundamentals" in example:
                query_example = example[:2500]
                break
        if query_example is None:
            query_example = _canonical_query_example(table_name, module)
        description = ""
        if "收录了" in context:
            match = re.search(r"收录了([^。；;]{4,160})[。；;]", context)
            if match:
                description = norm_space(match.group(1))
        doc = TableDoc(
            table_name=table_name,
            module=module,
            chinese_name=heading_title,
            section=section,
            description=description,
            query_example=query_example,
            source_url=source_url(spec.name),
            anchor=anchor_for(table, spec.name),
            columns=columns,
        )
        if table_name in tables:
            tables[table_name] = merge_table_docs(tables[table_name], doc)
        else:
            tables[table_name] = doc
    return list(tables.values())


def merge_table_docs(a: TableDoc, b: TableDoc) -> TableDoc:
    best, other = (a, b) if (len(a.columns), len(a.description)) >= (len(b.columns), len(b.description)) else (b, a)
    merged = copy.deepcopy(best)
    if len(other.chinese_name) > len(merged.chinese_name):
        merged.chinese_name = other.chinese_name
    if len(other.description) > len(merged.description):
        merged.description = other.description
    if not merged.query_example or len(other.query_example or "") > len(merged.query_example):
        merged.query_example = other.query_example
    columns = {col.column_name: copy.copy(col) for col in merged.columns}
    for col in other.columns:
        if col.column_name not in columns:
            columns[col.column_name] = copy.copy(col)
        else:
            cur = columns[col.column_name]
            if len(col.meaning) > len(cur.meaning):
                cur.meaning = col.meaning
            if len(col.description) > len(cur.description):
                cur.description = col.description
            if not cur.column_type and col.column_type:
                cur.column_type = col.column_type
    merged.columns = list(columns.values())
    return merged


# ---------------------------------------------------------------------------
# Page parse and cross-page merge


def merge_function_docs(a: FunctionDoc, b: FunctionDoc) -> FunctionDoc:
    """Merge two copies field-by-field instead of last-write-wins."""

    def score(doc: FunctionDoc) -> float:
        desc_score = min(len(doc.description), 1200) * 0.5
        if doc.description in {"参数", "示例", "返回值"}:
            desc_score = 0
        return (
            doc.priority * 10
            + desc_score
            + len(doc.params) * 18
            + len(doc.warnings) * 8
            + (120 if doc.call_signature else 0)
            + (90 if doc.example_code else 0)
            + (35 if doc.return_type else 0)
        )

    best, other = (a, b) if score(a) >= score(b) else (b, a)
    merged = copy.deepcopy(best)

    def better_text(x: str | None, y: str | None, *, cap: int = 3000) -> str:
        x = x or ""
        y = y or ""
        if x in {"参数", "示例", "返回值"}:
            return y[:cap]
        if y in {"参数", "示例", "返回值"}:
            return x[:cap]

        def quality(text: str) -> int:
            if not text:
                return -1
            stripped = text.lstrip()
            score = min(len(text), 1600)
            # Large asset-table catalogues sometimes follow a legitimate API
            # article in malformed source HTML.  They are useful table data but
            # must never become the function's prose description merely because
            # they are longer.
            if re.match(r"^(?:表名|名称|字段|参数名称)\s*(?:\n|$)", stripped):
                score -= 3000
            if "**表结构" in stripped[:700] or "描述 / 更新时间" in stripped[:300]:
                score -= 3000
            if stripped.startswith("|") or stripped.count("|") > 8:
                score -= 1500
            return score

        return (y if quality(y) > quality(x) else x)[:cap]

    merged.description = better_text(a.description, b.description)
    merged.chinese_name = better_text(a.chinese_name, b.chinese_name, cap=500)
    merged.return_type = better_text(a.return_type, b.return_type, cap=600) or None

    def sig_score(sig: str | None) -> tuple[int, int]:
        return (len(signature_params(sig)), len(sig or "")) if sig else (0, 0)

    merged.call_signature = max((a.call_signature, b.call_signature), key=sig_score)

    def example_score(text: str | None) -> tuple[int, int]:
        if not text:
            return (0, 0)
        return (text.count("\n"), min(len(text), 16000))

    merged.example_code = max((a.example_code, b.example_code), key=example_score)

    params: dict[str, ParamDoc] = {}
    positions: dict[str, int] = {}
    for source in (a, b):
        for param in source.params:
            if param.param_name not in params:
                params[param.param_name] = copy.copy(param)
                positions[param.param_name] = param.position
            else:
                cur = params[param.param_name]
                if len(param.description) > len(cur.description):
                    cur.description = param.description
                if not cur.param_type and param.param_type:
                    cur.param_type = param.param_type
                if cur.default_value is None and param.default_value is not None:
                    cur.default_value = param.default_value
                cur.is_required = 0 if cur.default_value is not None or param.default_value is not None else min(cur.is_required, param.is_required)
                positions[param.param_name] = min(positions[param.param_name], param.position)
    merged.params = sorted(params.values(), key=lambda p: positions.get(p.param_name, p.position))
    for idx, param in enumerate(merged.params):
        param.position = idx

    category_rank = {
        "future_function": 7,
        "deprecated": 6,
        "engine_diff": 5,
        "date_boundary": 4,
        "market_status": 3,
        "limit": 2,
        "general": 1,
    }
    warnings: dict[str, WarningDoc] = {}
    for source in (a, b):
        for warning in source.warnings:
            key = re.sub(r"\s+", "", warning.content)
            if key not in warnings or category_rank.get(warning.category, 0) > category_rank.get(warnings[key].category, 0):
                warnings[key] = copy.copy(warning)
    merged.warnings = list(warnings.values())
    return merged


def parse_page(spec: PageSpec, html: str, tree: dict | None = None) -> ParsedPage:
    """Parse one raw ``getContent`` HTML payload."""
    del tree  # The tree is reserved for future anchor refinement; headings carry ids today.
    soup = BeautifulSoup(html, "html.parser")
    parsed = ParsedPage(spec=spec)
    parsed.objects.extend(parse_objects(soup, spec))

    by_name: dict[str, FunctionDoc] = {}

    def add(doc: FunctionDoc) -> None:
        if not is_valid_function_name(doc.function_name, page_name=spec.name):
            return
        # Alpha pages must stay exactly inside their own numeric namespace.
        if spec.name in {"Alpha101", "Alpha191"} and not re.fullmatch(r"alpha_\d{3}", doc.function_name):
            return
        # JQData uses alpha_NNN in prose/examples while discussing the Alpha
        # libraries; those mentions are not unprefixed API functions.
        if spec.namespace not in {"alpha101", "alpha191"} and re.fullmatch(r"alpha_\d{3}", doc.function_name):
            return
        if doc.function_name in by_name:
            by_name[doc.function_name] = merge_function_docs(by_name[doc.function_name], doc)
        else:
            by_name[doc.function_name] = doc

    for doc in parse_group_functions(soup, spec):
        add(doc)
    for doc in parse_heading_functions(soup, spec):
        add(doc)
    parsed.functions.extend(by_name.values())
    parsed.tables.extend(parse_tables(soup, spec))
    return parsed


def merge_parsed_pages(pages: Sequence[ParsedPage]) -> tuple[list[FunctionDoc], list[ObjectDoc], list[TableDoc]]:
    """Merge all parsed pages without last-write-wins data loss.

    The four pages documenting the common platform/JQData API share one merge
    key per function name.  Asset-specific and formula namespaces stay separate;
    in particular ``alpha101.alpha_001`` and ``alpha191.alpha_001`` can never
    collapse into each other.
    """
    functions: dict[str, FunctionDoc] = {}
    for page in pages:
        for doc in page.functions:
            if page.spec.name in SHARED_CORE_PAGES:
                key = f"shared:{doc.function_name}"
            else:
                key = f"{doc.namespace}:{doc.function_name}"
            if key in functions:
                functions[key] = merge_function_docs(functions[key], doc)
            else:
                functions[key] = copy.deepcopy(doc)

    objects: dict[str, ObjectDoc] = {}
    for page in pages:
        for obj in page.objects:
            if obj.object_name in objects:
                objects[obj.object_name] = merge_object_docs(objects[obj.object_name], obj)
            else:
                objects[obj.object_name] = copy.deepcopy(obj)

    tables: dict[str, TableDoc] = {}
    for page in pages:
        for table in page.tables:
            if table.table_name in tables:
                tables[table.table_name] = merge_table_docs(tables[table.table_name], table)
            else:
                tables[table.table_name] = copy.deepcopy(table)

    return list(functions.values()), list(objects.values()), list(tables.values())
