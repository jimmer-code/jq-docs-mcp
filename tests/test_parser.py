from __future__ import annotations

import keyword
import re
from pathlib import Path

import pytest

from jq_docs_mcp.scraper.pages import PAGE_SPECS, get_page_spec
from jq_docs_mcp.scraper.parser import merge_parsed_pages, parse_page

RAW_DIR = Path(__file__).resolve().parents[2] / "exp" / "raw_20"
ASCII_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _cached_page(name: str):
    path = RAW_DIR / f"{name}.html"
    if not path.exists():
        pytest.skip(f"raw fixture not available: {path}")
    return parse_page(get_page_spec(name), path.read_text(encoding="utf-8"))


def test_all_twenty_pages_are_declared_with_namespaces() -> None:
    expected = {
        "api", "JQDatadoc", "JQData", "stock", "fund", "OTCfund", "future", "option", "bond", "index",
        "factor", "factor_values", "technicalanalysis", "Alpha101", "Alpha191", "macroData", "plateData",
        "optimizer", "Public", "jqdatasdkapi",
    }
    assert {p.name for p in PAGE_SPECS} == expected
    assert len(PAGE_SPECS) == 20
    assert len({p.name.lower() for p in PAGE_SPECS}) == 20
    assert get_page_spec("alpha101").name == "Alpha101"


def test_group_parser_preserves_example_newlines_and_defaults() -> None:
    page = _cached_page("api")
    run_daily = next(d for d in page.functions if d.function_name == "run_daily")
    params = {p.param_name: p for p in run_daily.params}
    assert params["time"].default_value == "'9:30'"
    assert params["time"].is_required == 0
    assert params["func"].is_required == 1
    assert run_daily.example_code and "\n" in run_daily.example_code
    assert run_daily.source_url.endswith("?name=api")


def test_parser_never_extracts_definitions_or_query_chain_limit() -> None:
    page = _cached_page("api")
    names = {d.function_name for d in page.functions}
    assert "initialize" in names
    assert "definitialize" not in names
    assert "classOrderStatus" not in names
    assert "limit" not in names
    assert all(not n.startswith("def") for n in names)


def test_function_names_and_params_are_identifiers() -> None:
    parsed = [_cached_page(name) for name in ("api", "JQDatadoc", "JQData", "stock", "technicalanalysis")]
    funcs, _, _ = merge_parsed_pages(parsed)
    for doc in funcs:
        assert ASCII_IDENT_RE.fullmatch(doc.function_name), doc.function_name
        assert not keyword.iskeyword(doc.function_name)
        assert not doc.function_name.startswith("_")
        for param in doc.params:
            assert ASCII_IDENT_RE.fullmatch(param.param_name), (doc.function_name, param.param_name)
            assert len(param.param_name) <= 40


def test_macro_tables_have_real_columns_not_cctv_shape() -> None:
    page = _cached_page("macroData")
    mac_tables = [t for t in page.tables if t.table_name.startswith("MAC_")]
    assert len(mac_tables) >= 100
    assert all(len(t.columns) >= 3 for t in mac_tables)
    assert all({c.column_name for c in t.columns} != {"day", "title", "content"} for t in mac_tables)
    assert any(any(c.column_type for c in t.columns) for t in mac_tables)


def test_alpha_namespaces_do_not_collapse() -> None:
    a101 = _cached_page("Alpha101")
    a191 = _cached_page("Alpha191")
    funcs, _, _ = merge_parsed_pages([a101, a191])
    rows = {(d.namespace, d.function_name) for d in funcs if d.function_name.startswith("alpha_")}
    assert ("alpha101", "alpha_001") in rows
    assert ("alpha191", "alpha_001") in rows
    assert len([d for d in funcs if d.namespace == "alpha101"]) >= 50
    assert len([d for d in funcs if d.namespace == "alpha191"]) >= 150


def test_technical_analysis_and_objects_have_expected_coverage() -> None:
    ta = _cached_page("technicalanalysis")
    assert len([d for d in ta.functions if d.namespace == "technical_analysis"]) > 80
    api = _cached_page("api")
    object_names = {o.object_name for o in api.objects}
    assert {"Context", "Portfolio", "SubPortfolio", "Position", "Order", "Trade", "SecurityUnitData", "OrderStatus"} <= object_names
    context = next(o for o in api.objects if o.object_name == "Context")
    assert {a.attr_name for a in context.attrs} >= {"current_dt", "portfolio"}
