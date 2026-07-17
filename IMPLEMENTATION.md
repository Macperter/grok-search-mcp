# mcp-grok-websearch 实现文档

## 项目概述

`mcp-grok-websearch` 是一个 MCP（Model Context Protocol）服务器，将 [Grok Build CLI](https://x.ai/cli) 内置的联网能力封装为标准 MCP 工具，供 Codex、Claude Desktop、Cursor 等任意 MCP 兼容 Agent 调用。

工具名称保持为 `web_search`，通过 `action` 参数区分三种操作：网页搜索、页面读取、页内查找。

---

## 技术栈

| 组件 | 版本/说明 |
|---|---|
| Python | ≥ 3.10 |
| MCP SDK | `mcp[cli]` ≥ 1.9.0（FastMCP） |
| Grok Build CLI | 0.2.93（本机路径 `/home/imt/mybin/grok`） |
| 包管理 | `uv` 0.11.25 + `hatchling` |
| 传输协议 | stdio（标准 MCP 传输，兼容 `uvx`） |
| 测试 | `pytest` ≥ 8.0、`pytest-asyncio` ≥ 0.23 |

---

## 项目结构

```
grok_search_mcp/
├── src/
│   └── mcp_grok_websearch/
│       ├── __init__.py          # 版本号声明
│       └── server.py            # MCP server 核心实现
├── tests/
│   └── test_server.py           # 78 个单元测试（全离线）
├── pyproject.toml               # 构建配置 + 依赖声明
├── REQUIREMENTS.md              # 功能需求文档
├── IMPLEMENTATION.md            # 本文档
├── README.md                    # 用户文档
├── uv.lock                      # 锁定依赖版本
└── dist/
    ├── mcp_grok_websearch-0.1.0.tar.gz
    └── mcp_grok_websearch-0.1.0-py3-none-any.whl
```

---

## 已完成功能

### 1. `web_search` MCP 工具（v2 — 统一入口）

**接口签名：**
```python
async def web_search(
    action: str = "search",
    query: str | None = None,
    max_results: int = 5,
    url: str | None = None,
    max_chars: int = 20_000,
    pattern: str | None = None,
    match_type: str = "literal",
    case_sensitive: bool = False,
    context_lines: int = 50,
    max_matches: int = 50,
) -> str
```

**返回值：** 所有 action 均返回一个 UTF-8 JSON 字符串，不含 Markdown 围栏或前言。

#### 1.1 action 枚举

| action | 作用 | 必填参数 |
|---|---|---|
| `search`（默认） | 搜索网页，返回多条来源结果 | `query` |
| `open_page` | 打开指定 URL，提取标题和正文 | `url` |
| `find_in_page` | 打开指定 URL，逐行查找模式 | `url`、`pattern` |

#### 1.2 向后兼容

旧版 `web_search(query=..., max_results=...)` 调用方式完全有效，因为 `action` 默认为 `search`。返回格式已从纯文本升级为 JSON，这是新版本契约。

---

### 2. 返回 JSON 结构

#### search — 有结果
```json
{
  "action": "search",
  "status": "completed",
  "query": "Model Context Protocol",
  "results": [
    {
      "rank": 1,
      "title": "...",
      "url": "https://example.com",
      "domain": "example.com",
      "summary": "...",
      "snippet": "...",
      "snippet_truncated": false,
      "published_at": "2026-07-17T00:00:00Z",
      "last_crawled_at": null,
      "citation_id": "web:0"
    }
  ],
  "total_results": 1,
  "truncated": false
}
```

#### search — 无结果
```json
{
  "action": "search",
  "status": "no_results",
  "query": "...",
  "results": [],
  "total_results": 0,
  "truncated": false,
  "message": "No results found."
}
```

#### open_page
```json
{
  "action": "open_page",
  "status": "completed",
  "url": "https://example.com",
  "title": "Example",
  "content": "Markdown body...",
  "compressed": false,
  "original_chars": 12345,
  "returned_chars": 12345
}
```

#### find_in_page — 有匹配
```json
{
  "action": "find_in_page",
  "status": "completed",
  "url": "https://example.com",
  "pattern": "foo",
  "match_type": "literal",
  "case_sensitive": false,
  "context_lines": 2,
  "matches": [
    {
      "line_number": 3,
      "text": "foo bar",
      "match_count": 1,
      "context_before": [{"line_number": 1, "text": "..."}],
      "context_after":  [{"line_number": 4, "text": "..."}]
    }
  ],
  "total_matches": 1,
  "returned_matches": 1,
  "truncated": false
}
```

#### find_in_page — 无匹配
```json
{
  "action": "find_in_page",
  "status": "no_matches",
  ...
  "matches": [],
  "total_matches": 0,
  "returned_matches": 0,
  "truncated": false,
  "message": "No matches found."
}
```

---

### 3. grok CLI 调用机制

底层通过 `asyncio.create_subprocess_exec` 异步调用，三个 action 共用同一封装：

```bash
grok \
  --no-auto-update \
  --disallowed-tools run_terminal_cmd \
  --output-format plain \
  --max-turns 10 \
  -p "<prompt>"
```

**关键设计决策：**

| 参数 | 原因 |
|---|---|
| `--no-auto-update` | 禁止后台更新检查，防止干扰脚本输出 |
| `--disallowed-tools run_terminal_cmd` | 规避 grok ≤ 0.2.93 无头模式 bug |
| `--output-format plain` | 返回纯文本，便于 JSON 提取 |
| `--max-turns 10` | 较旧版 5 轮提高，为 open_page 等多步操作预留轮数 |

**各 action 的 prompt 策略：**
- `search`：要求 grok 调用 web_search 并以指定 JSON schema 返回结构化结果
- `open_page` / `find_in_page`：要求 grok 调用 open_page 或网页浏览能力，以 `{title, content}` JSON 返回页面全文；`find_in_page` 在获得内容后于 Python 侧完成逐行匹配，不依赖 grok 理解匹配语义

---

### 4. JSON 提取（`_extract_json`）

grok 输出可能附带 Markdown 代码围栏（` ```json ... ``` `）或对话前言。`_extract_json` 负责：
1. 剥除所有 ` ``` ` 围栏
2. 定位第一个 `{`，用带字符串感知的括号计数器找到配对的 `}`
3. 解析子串为 `dict`；任何异常转为 `ValueError`（触发 MCP tool error）

---

### 5. 参数校验

**action 校验：** 未知 action 立即抛出 `ValueError`。

**不适用参数检测：** 使用模块级 `_INAPPLICABLE` 映射，发现调用方为当前 action 传入了非默认值的不适用参数时抛出错误。参数归属如下：

| 参数集 | 适用 action |
|---|---|
| `query`、`max_results` | `search` 独占 |
| `max_chars` | `open_page` 独占 |
| `url` | `open_page` 和 `find_in_page` 共用 |
| `pattern`、`match_type`、`case_sensitive`、`context_lines`、`max_matches` | `find_in_page` 独占 |

**参数 clamp：**

| 参数 | 范围 |
|---|---|
| `max_results` | 1–30 |
| `max_chars` | 1–100 000 |
| `context_lines` | 0–10 000 |
| `max_matches` | 1–1 000 |

**URL 校验：** 必须为绝对 URL，scheme 仅允许 `http` / `https`。

**正则预校验：** `match_type=regex` 时在发起网络请求前预编译并校验，非法正则立即报错。

---

### 6. find_in_page 匹配实现（`_build_line_matcher`）

匹配完全在 Python 侧完成，支持四种组合：

| match_type | case_sensitive | 实现 |
|---|---|---|
| `literal` | `false` | `line.lower().find(pat_lower, ...)` 非重叠计数 |
| `literal` | `true` | `line.find(pattern, ...)` 非重叠计数 |
| `regex` | `false` | `re.compile(pattern, IGNORECASE)` |
| `regex` | `true` | `re.compile(pattern)` |

- 行号从 `0` 开始，结果按行号升序
- 同一行只生成一条记录，`match_count` 统计该行非重叠命中次数
- `context_lines=0` 时 `context_before` / `context_after` 均为空列表
- `max_matches` 限制返回的匹配行记录数（不是单行命中次数）

---

### 7. 鉴权（两者兼容）

优先级顺序：
1. 环境变量 `GROK_CODE_XAI_API_KEY` 或 `XAI_API_KEY`，注入子进程环境
2. 若无 Key，复用宿主机已有的 `grok login` OAuth session

---

### 8. grok 二进制定位

按优先级依次查找：
1. `PATH`（`shutil.which("grok")`）
2. `~/mybin/grok`
3. `~/.local/bin/grok`
4. `~/bin/grok`
5. `/usr/local/bin/grok`
6. `/usr/bin/grok`

找不到时抛出带提示信息的 `FileNotFoundError`，调用方统一包装为 MCP tool error。

---

### 9. 错误处理

所有错误通过抛出 `ValueError` 传递给 FastMCP，FastMCP 将其转为 `isError: true` 的 MCP tool error 响应，不使用 `status: "error"` JSON 包装。

| 错误场景 | 处理方式 |
|---|---|
| 未知 action / 不适用参数 / 必填缺失 | 在参数校验阶段立即抛出 |
| 非绝对 URL / 非 http/https | `_validate_url()` 抛出 |
| 非法正则 | 预编译时抛出 |
| grok 未找到 | `_find_grok()` 抛出 `FileNotFoundError`，包装为 `ValueError` |
| 鉴权失败 | `_run_grok()` 检测 stderr 关键字后抛出 |
| 执行超时（90 秒） | `asyncio.wait_for` 超时，kill 子进程，抛出 `ValueError` |
| grok 非零退出 | 抛出含 stderr 的 `ValueError` |
| grok 输出无法解析 | `_extract_json()` 抛出 `ValueError` |
| 单条搜索结果 URL 非法 | 丢弃该条，不影响整个请求 |

---

### 10. MCP stdio 协议

服务器通过标准 JSON-RPC over stdio 工作，符合 MCP 2024-11-05 规范：

```
initialize → serverInfo + capabilities
notifications/initialized
tools/list → [web_search schema]  # 仅一个工具
tools/call → JSON string
```

---

### 11. 测试（`tests/test_server.py`）

78 个单元测试，全部离线运行（mock `_run_grok`），覆盖：

| 测试类 | 覆盖内容 |
|---|---|
| `TestExtractJson` | 正常 JSON、代码围栏、前言剥除、无 JSON、括号不平衡、非法 JSON |
| `TestValidateUrl` | http/https 合法、相对 URL、ftp、无 scheme、空字符串 |
| `TestFindGrok` | PATH 命中、候选路径命中、完全找不到 |
| `TestBuildLineMatcher` | literal/regex × 大小写敏感/不敏感，count 非重叠 |
| `TestDoSearch` | 正常结果、无结果、snippet 截断、非法 URL 丢弃、max_results 截断、rank/citation_id/domain 生成、解析失败、CLI 错误 |
| `TestDoOpenPage` | 正常、max_chars 截断、边界值、解析失败 |
| `TestDoFindInPage` | literal/regex 匹配、无匹配、context_lines、行号 0-based、同行多次命中、大小写、max_matches 截断、文件首尾上下文 |
| `TestWebSearchValidation` | 所有参数校验路径、inapplicable params、clamp、旧调用兼容 |
| `TestWebSearchRoundTrip` | 三个 action 端到端 JSON 格式、超时/鉴权错误传播 |

运行：
```bash
uv sync --extra dev
uv run pytest tests/ -v
```

---

## 使用方式

### uvx 直接运行

```bash
uvx mcp-grok-websearch
```

### Agent MCP 配置

**基础配置（使用 grok login）：**
```json
{
  "mcpServers": {
    "websearch": {
      "command": "uvx",
      "args": ["mcp-grok-websearch"]
    }
  }
}
```

**API Key 配置：**
```json
{
  "mcpServers": {
    "websearch": {
      "command": "uvx",
      "args": ["mcp-grok-websearch"],
      "env": {
        "GROK_CODE_XAI_API_KEY": "xai-..."
      }
    }
  }
}
```

配置文件位置参考：
- Codex：`~/.codex/config.json`
- Claude Desktop（macOS）：`~/Library/Application Support/Claude/claude_desktop_config.json`
- Claude Desktop（Linux）：`~/.config/Claude/claude_desktop_config.json`

---

## 待完成（发布步骤）

```bash
# 重新构建包（包含新功能）
uv build

# 安装 twine 并上传到 PyPI（需要 PyPI 账号和 API token）
uv tool install twine
uvx twine upload dist/*
```

---

## 已知限制

- 依赖本机安装的 grok Build CLI，不能脱离 grok 独立运行
- grok ≤ 0.2.93 存在 `run_terminal_cmd` 无头模式 bug，通过 `--disallowed-tools` 规避；后续版本修复后可移除该 workaround
- `open_page` 内容超过 `max_chars` 时截断前 N 个字符（字符级截断，非语义压缩）；压缩策略可后续迭代
- 搜索结果质量、页面抓取完整性均取决于 grok 模型及其内置工具的实时能力
