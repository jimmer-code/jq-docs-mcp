# jq-docs-mcp

聚宽（JoinQuant）公开 API 文档 MCP Server。把 20 个公开文档页里的函数签名、参数默认值、未来函数与避坑提示、策略对象、数据表和字段含义，整理成一个随包发布的本地 SQLite 知识库，让 AI 编程助手在离线状态下准确查文档。

查询全程只读本地数据库：**零登录、零流量、运行时零网络请求**。

## 核心特性

- **20 页公开文档全覆盖**：策略 API、JQData、股票/基金/期货/期权/债券/指数、因子库、Alpha101/Alpha191、技术指标、宏观、板块、组合优化等。
- **零登录依赖**：文档抓取走聚宽公开帮助页，不需要账号、Cookie 或 Token；服务运行时也不联网。
- **参数默认值齐全**：1,862 个参数中 1,084 个带默认值，755 个必填，直接给出可复制的调用形态。
- **未来函数与避坑提示**：140 条风险提示，覆盖未来函数、日期边界、接口弃用、配额限制、回测/研究环境差异、停牌与涨跌停等。
- **中文语义字段反查**：5,039 个表字段，支持「市盈率」「净资产收益率」「北向资金」这类中文说法直接定位到 `valuation.pe_ratio`、`indicator.roe`、`STK_ML_QUOTA` 等真实字段。
- **渐进式返回，节省 Token**：搜索只回 top-K 摘要卡片，并给出下一步该调哪个工具；完整文档、示例代码、全量字段按需展开。按 o200k 分词实测，`search_jq_docs("市盈率")` 约 256 tokens，而完整 `get_function_doc("get_price")` 约 2,489 tokens。
- **双传输**：默认 stdio，也支持 Streamable HTTP；同时提供 3 个 MCP Resources。

## 数据覆盖

以下数字来自知识库 `meta` 表实测（schema 2.0，构建于 2026-12-03）：

| 维度 | 数量 | 说明 |
|---|---:|---|
| 覆盖文档页 | 20 | 全部为聚宽公开帮助页 |
| 函数 / 方法 | 543 | 平台 API、JQData、因子、技术指标等 |
| 函数参数 | 1,862 | 带默认值 1,084，必填 755 |
| 风险提示 | 140 | 未来函数 33、通用 53、日期边界 21、配额 16、弃用 8、环境差异 6、交易状态 3 |
| 策略对象 | 10 | `Context`、`Portfolio`、`Position`、`Order`、`Trade` 等 |
| 对象属性 | 99 | 对象字段与含义 |
| 数据表 | 195 | 宏观 115、财务 45、基金 10、债券 8、期权 7、板块 4 等 |
| 表字段 | 5,039 | 含字段类型、中文含义与说明 |
| 全文索引 | 5,787 行 | FTS5，实体与索引一一对应 |
| 知识库体积 | 10.5 MiB | 随 wheel 一起发布 |

函数按领域分布：

| 领域 | 函数数 |
|---|---:|
| Alpha191 / Alpha101 / 因子库 | 191 / 82 / 40 |
| 技术指标 | 99 |
| 核心策略 API | 84 |
| JQData | 25 |
| 指数、期货、期权、基金、优化器等 | 22 |

## v1.0.0 vs v2.0.0 实测对比

以下数字由仓库内置评测脚本 `eval/run_retrieval_eval.py`（70 条真实查询）与 `eval/run_e2e_ast_eval.py`（10 个真实聚宽策略 AST + 白名单校验）实测得出：

| 指标 | v1.0.0 | v2.0.0 |
|---|---:|---:|
| 覆盖公开文档页 | 9 页 | **20 页** |
| Recall@5（70 题检索回归） | 54.3% | **100.0%** |
| Recall@1 / MRR@10 | 40.0% / 0.461 | **95.7% / 0.974** |
| 零结果率 | 27.1% | **0.0%** |
| 平均响应 Token（`cl100k_base`） | 537 | **407（-24.2%）** |
| 10 策略 AST 校验错误数 | 14 | **0** |
| 函数 / 对象 / 字段接地率 | 73.9% / 0% / 79.0% | **100% / 100% / 100%** |
| 每策略平均工具调用轮数 | 10.3 次 | **7.6 次（-26.2%）** |

## 快速安装

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)，已发布至 [PyPI](https://pypi.org/project/jq-docs-mcp/)：

```bash
# 直接通过 uvx 运行（推荐，零配置）
uvx jq-docs-mcp

# 或全局安装
uv tool install jq-docs-mcp

# 从源码本地安装（开发调试用）
git clone https://github.com/jimmer-code/jq-docs-mcp.git
cd jq-docs-mcp
uv tool install .
```

安装后命令为 `jq-docs-mcp`。如果使用 `uvx`，每次启动都会复用 uv 缓存，冷启动约 0.5 秒。

### Claude Code

```bash
claude mcp add jq-docs -- uvx jq-docs-mcp
```

用源码安装时把命令换成 `jq-docs-mcp`：

```bash
claude mcp add jq-docs -- jq-docs-mcp
```

### Cursor / Claude Desktop

在 MCP 配置文件中加入：

```json
{
  "mcpServers": {
    "jq-docs": {
      "command": "uvx",
      "args": ["jq-docs-mcp"]
    }
  }
}
```

Cursor 的配置文件是 `~/.cursor/mcp.json`；Claude Desktop 是 `claude_desktop_config.json`。Windows 上若找不到 `uvx`，把 `command` 写成 `uvx.exe` 的绝对路径。

### Codex

在 `~/.codex/config.toml` 中加入：

```toml
[mcp_servers.jq-docs]
command = "uvx"
args = ["jq-docs-mcp"]
```

### 通用 MCP JSON

任何支持 stdio MCP 的客户端都可以用同一份配置：

```json
{
  "mcpServers": {
    "jq-docs": {
      "command": "uvx",
      "args": ["jq-docs-mcp"],
      "env": {}
    }
  }
}
```

### 命令行

```bash
# stdio（默认，供 MCP 客户端拉起）
jq-docs-mcp

# Streamable HTTP
jq-docs-mcp --transport http --host 127.0.0.1 --port 8000

# 使用自定义知识库（也可用环境变量 JQ_DB_PATH）
jq-docs-mcp --db /path/to/jq_knowledge.db

# 版本
jq-docs-mcp --version
```

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--transport` | `stdio` | `stdio` 或 `http` |
| `--host` | `127.0.0.1` | HTTP 监听地址 |
| `--port` | `8000` | HTTP 监听端口 |
| `--db` | 包内数据库 | 自定义 `jq_knowledge.db` 路径 |
| `--version` | — | 打印版本 |

## MCP 工具

### `search_jq_docs`

渐进式检索函数、策略对象、数据表和字段。命中函数名或对象名时直接返回完整文档；否则返回 top-K 摘要卡片，并附带下一步建议。

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `query` | string | 必填 | 中英文、错别字、自然语言均可 |
| `entity_type` | `all` / `function` / `table` / `column` / `object` | `all` | 限定实体类型 |
| `limit` | int | `5` | 返回条数 |

```python
search_jq_docs("市盈率", limit=3)
```

```text
## Search Results: `市盈率` — top 3
1. **valuation.pe_ratio_lyr** `column` — 市盈率(PE)
   `column` · `col:valuation.pe_ratio_lyr` → `get_table_schema("valuation", column_filter="pe_ratio_lyr")`
2. **valuation.pe_ratio** `column` — 市盈率(PE, TTM)
   `column` · `col:valuation.pe_ratio` → `get_table_schema("valuation", column_filter="pe_ratio")`
3. **valuation.code** `column` — 股票代码
   `column` · `col:valuation.code` → `get_table_schema("valuation", column_filter="code")`
```

### `get_function_doc`

返回一个函数或策略对象的完整文档：签名、参数表（含类型、是否必填、默认值）、风险提示、返回类型和官方来源链接。

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `name` | string | 必填 | 函数名或对象名，如 `get_price`、`Context` |
| `include_examples` | bool | `false` | 是否附带示例代码 |

```python
get_function_doc("get_price")
get_function_doc("Context")
get_function_doc("get_bars", include_examples=True)
```

找不到时会给出最接近的函数名建议，并用 `get_function_doc("建议名")` 指路。

### `get_table_schema`

数据表字段反查与分页浏览。支持中文别名（如「资产负债表」→ `balance`、「估值表」→ `valuation`）；`column_filter` 会同时匹配字段名、中文含义和字段说明。

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `table_name` | string | 必填 | 表名或常用别名 |
| `column_filter` | string / null | `null` | 按字段名或含义过滤 |
| `limit` | int | `25` | 每页条数，取值 1–200 |
| `offset` | int | `0` | 偏移量 |

```python
get_table_schema("valuation", column_filter="市盈")
```

输出节选（字段说明已截断）：

```text
# Table: `valuation` — 估值数据（市值、市盈率、市净率等）
**Columns:** showing 1–2 of 2 matching `市盈`

| Column | Type | Meaning | Description |
|---|---|---|---|
| pe_ratio | - | 市盈率(PE, TTM) | 每股市价为每股收益的倍数…… |
| pe_ratio_lyr | - | 市盈率(PE) | 以上一年度每股盈利计算的静态市盈率…… |
```

剩余字段会用 `get_table_schema("valuation", limit=25, offset=25)` 提示翻页。`limit` 超过 200 会按 200 截断。

### `list_catalog`

列出文档分区、数据表或策略对象目录，适合先看全貌再检索。

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `scope` | `sections` / `tables` / `objects` | `sections` | 目录类型 |
| `filter` | string / null | `null` | 按关键词过滤条目 |
| `limit` | int | `40` | 返回条数，取值 1–200 |

```python
list_catalog("tables", filter="财务")
list_catalog("objects")
```

## MCP Resources

| URI | 内容 |
|---|---|
| `jq://function/{name}` | 单个函数的完整文档，含示例代码（等价于 `include_examples=true`） |
| `jq://table/{table_name}` | 单张表的完整字段表（最多 50 行） |
| `jq://meta` | JSON 元数据：构建时间、文档页数、各类实体数量、内容哈希 |

`jq://meta` 适合让客户端自检知识库版本，例如比较 `built_at` 或 `content_sha256` 是否变化。

## Streamable HTTP

```bash
jq-docs-mcp --transport http --host 127.0.0.1 --port 8000
```

服务端点为 `http://127.0.0.1:8000/mcp`。用 FastMCP 客户端连接：

```python
import asyncio
from fastmcp import Client

async def main():
    async with Client("http://127.0.0.1:8000/mcp") as client:
        tools = await client.list_tools()
        print([tool.name for tool in tools])
        result = await client.call_tool("search_jq_docs", {"query": "市盈率"})
        print(result.content[0].text)

asyncio.run(main())
```

对外提供服务时建议放在反向代理之后，并自行加认证；服务本身不内置鉴权。

## Docker

```bash
docker build -t jq-docs-mcp .
docker run --rm -p 8000:8000 jq-docs-mcp
```

镜像内默认执行：

```bash
jq-docs-mcp --transport http --host 0.0.0.0 --port 8000
```

容器监听 `0.0.0.0:8000`，端点同样是 `/mcp`。知识库已打进镜像，运行时不访问外网。

## 更新知识库与质量体检

知识库重新构建需要联网抓取聚宽公开文档，并安装可选的抓取依赖：

```bash
uv sync --extra scraper

# 重新抓取并生成 src/jq_docs_mcp/data/jq_knowledge.db
uv run python -m jq_docs_mcp.scraper.build_db --refresh

# 只重建部分页面（页面名见 src/jq_docs_mcp/scraper/pages.py）
uv run python -m jq_docs_mcp.scraper.build_db --refresh --pages api JQDatadoc stock

# 指定缓存目录和输出路径
uv run python -m jq_docs_mcp.scraper.build_db \
  --cache-dir /tmp/jq-raw \
  --db-path /tmp/jq_knowledge.db \
  --refresh
```

`build_db` 会输出 JSON 统计（实体数量、`content_sha256`、`integrity_check` 等），并写入 `meta` 表。抓取缓存默认放在仓库外的 `exp/raw_20/`，不会进入 wheel 或 sdist。

质量体检：

```bash
# 12 项数据库质量门：完整性、数量、命名空间、FTS、meta 等
uv run python -m jq_docs_mcp.scraper.audit_db

# 单元与集成测试（tests/）
uv run pytest -q
```

`audit_db` 全部通过时最后一行是 `PASS`，失败返回非零退出码，可直接接进 CI。

开发仓库还带一套 v1/v2 检索对照基准：`eval/queries.jsonl`（70 条查询，覆盖精确函数、错别字、混合意图、中文表/字段、参数与避坑、v2 扩展六类场景）和 `eval/run_retrieval_eval.py`。脚本会从仓库 `main` 分支取出 v1.0.0 的 `server.py` 和数据库作为基线，逐条回放两版检索链路，输出 Recall@1、Recall@5、MRR@10、零结果率、平均 Token 与延迟；没有 v1 历史产物时无法运行。`eval/` 不随 wheel 或 sdist 发布。

## 开源协议

MIT License，见 [LICENSE](LICENSE)。

## 免责声明

- 数据抓取自聚宽（JoinQuant）公开帮助文档，文档版权归聚宽所有；本项目仅做本地索引与检索，与聚宽无隶属或合作关系。
- 文档内容可能随官方更新而滞后，交易接口、字段与权限请以聚宽官网和实际账户权限为准。
- 本项目只提供文档查询，不构成任何投资建议；据此做出的策略与交易决策风险自负。
