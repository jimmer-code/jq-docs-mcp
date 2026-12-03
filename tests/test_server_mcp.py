from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastmcp import Client

from jq_docs_mcp.server import create_server
from test_search import build_fixture_db


def text_of(result) -> str:
    if getattr(result, "data", None) is not None:
        return str(result.data)
    return "".join(getattr(item, "text", "") for item in result.content)


@pytest.fixture()
def fixture_db(tmp_path: Path) -> Path:
    return build_fixture_db(tmp_path / "fixture.db")


@pytest.mark.asyncio
async def test_list_tools_has_four_readonly_idempotent_tools(fixture_db: Path) -> None:
    server = create_server(fixture_db)
    async with Client(server) as client:
        tools = await client.list_tools()
    names = {tool.name for tool in tools}
    assert names == {"search_jq_docs", "get_function_doc", "get_table_schema", "list_catalog"}
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is False


@pytest.mark.asyncio
async def test_search_tool_exact_fast_path_and_progressive_cards(fixture_db: Path) -> None:
    server = create_server(fixture_db)
    async with Client(server) as client:
        exact = await client.call_tool("search_jq_docs", {"query": "get_price"})
        exact_text = text_of(exact)
        assert exact_text.startswith("# Function: `get_price`")
        assert "## Parameters" in exact_text
        assert "## ⚠️ 注意 / 避坑" in exact_text
        assert "Search Results" not in exact_text

        hits = await client.call_tool(
            "search_jq_docs", {"query": "市盈率 TTM 在财务估值表里对应哪个字段", "entity_type": "column", "limit": 3}
        )
        hits_text = text_of(hits)
        assert "Search Results" in hits_text
        assert "valuation.pe_ratio" in hits_text
        assert "get_table_schema(\"valuation\"" in hits_text

        warning_cards = await client.call_tool("search_jq_docs", {"query": "未来函数 get_price end_date", "limit": 3})
        assert "⚠️ 含未来函数/避坑提示" in text_of(warning_cards)


@pytest.mark.asyncio
async def test_get_function_doc_functions_objects_examples_and_suggestions(fixture_db: Path) -> None:
    server = create_server(fixture_db)
    async with Client(server) as client:
        compact = await client.call_tool("get_function_doc", {"name": "get_price"})
        compact_text = text_of(compact)
        assert "# Function: `get_price`" in compact_text
        assert "| Name | Type | Required | Default | Description |" in compact_text
        assert "'pre'" in compact_text
        assert "Example" not in compact_text

        full = await client.call_tool("get_function_doc", {"name": "get_price", "include_examples": True})
        assert "## Example" in text_of(full)
        assert "000001.XSHE" in text_of(full)

        alpha = await client.call_tool("get_function_doc", {"name": "alpha101.alpha_001"})
        assert "# Function: `alpha101.alpha_001`" in text_of(alpha)

        alpha_bare = await client.call_tool("get_function_doc", {"name": "alpha_001"})
        assert "# Function: `alpha101.alpha_001`" in text_of(alpha_bare)

        obj = await client.call_tool("get_function_doc", {"name": "Context"})
        obj_text = text_of(obj)
        assert "# Object: `Context`" in obj_text
        assert "portfolio" in obj_text

        missing = await client.call_tool("get_function_doc", {"name": "get_prices"})
        missing_text = text_of(missing)
        assert "Did you mean" in missing_text
        assert "`get_price`" in missing_text


@pytest.mark.asyncio
async def test_get_table_schema_alias_filter_pagination_and_suggestions(fixture_db: Path) -> None:
    server = create_server(fixture_db)
    async with Client(server) as client:
        alias = await client.call_tool("get_table_schema", {"table_name": "balance_sheet"})
        alias_text = text_of(alias)
        assert "# Table: `balance`" in alias_text
        assert "total_current_assets" in alias_text

        filtered = await client.call_tool(
            "get_table_schema", {"table_name": "balance", "column_filter": "total_current"}
        )
        filtered_text = text_of(filtered)
        assert "total_current_assets" in filtered_text
        assert "total_assets" not in filtered_text
        assert "of 1" in filtered_text

        page1 = await client.call_tool("get_table_schema", {"table_name": "valuation", "limit": 2, "offset": 0})
        page1_text = text_of(page1)
        assert "showing 1–2 of 4" in page1_text
        assert "offset=2" in page1_text

        page2 = await client.call_tool("get_table_schema", {"table_name": "valuation", "limit": 2, "offset": 2})
        assert "showing 3–4 of 4" in text_of(page2)

        missing = await client.call_tool("get_table_schema", {"table_name": "valution"})
        missing_text = text_of(missing)
        assert "Did you mean" in missing_text
        assert "`valuation`" in missing_text


@pytest.mark.asyncio
async def test_list_catalog_scopes(fixture_db: Path) -> None:
    server = create_server(fixture_db)
    async with Client(server) as client:
        sections = await client.call_tool("list_catalog", {"scope": "sections"})
        sections_text = text_of(sections)
        assert "# Catalog: `sections`" in sections_text
        assert "股票数据" in sections_text

        tables = await client.call_tool("list_catalog", {"scope": "tables", "filter": "估值"})
        tables_text = text_of(tables)
        assert "`valuation`" in tables_text
        assert "`income`" not in tables_text

        objects = await client.call_tool("list_catalog", {"scope": "objects"})
        objects_text = text_of(objects)
        assert "`Context`" in objects_text
        assert "attributes" in objects_text


@pytest.mark.asyncio
async def test_resources_templates_and_reads(fixture_db: Path) -> None:
    server = create_server(fixture_db)
    async with Client(server) as client:
        resources = await client.list_resources()
        assert any(str(resource.uri) == "jq://meta" for resource in resources)

        templates = await client.list_resource_templates()
        template_uris = {template.uri_template for template in templates}
        assert "jq://function/{name}" in template_uris
        assert "jq://table/{table_name}" in template_uris

        function_contents = await client.read_resource("jq://function/get_price")
        function_text = function_contents[0].text
        assert "# Function: `get_price`" in function_text
        assert "## Example" in function_text

        object_contents = await client.read_resource("jq://function/Context")
        assert "# Object: `Context`" in object_contents[0].text

        table_contents = await client.read_resource("jq://table/valuation")
        table_text = table_contents[0].text
        assert "# Table: `valuation`" in table_text
        assert "of 4" in table_text

        meta_contents = await client.read_resource("jq://meta")
        meta = json.loads(meta_contents[0].text)
        assert meta["schema_version"] == "2.0"
        assert meta["source"] == "fixture"
