# mcp-grok-websearch 新功能需求

> 文档状态：需求已确认
> 目标：在保留现有调用入口的基础上，将 `web_search` 升级为统一的搜索与网页阅读工具。

## 1. 背景

当前 MCP 服务器只暴露 `web_search`，通过 Grok Build CLI 执行搜索，并返回 `Title/URL/Summary` 纯文本。Codex 和 Grok Build 的搜索链路还支持 `open_page` 与 `find_in_page`，可用于读取单个网页和定位页面内容。

本次将三个能力统一到一个 MCP 工具中，通过 `action` 区分操作，并把返回值升级为稳定的 JSON 字符串结构。

## 2. 目标与范围

### 2.1 本次目标

- 保留 `web_search(query=...)` 的现有调用方式。
- 新增 `open_page` 与 `find_in_page` action。
- 为三个 action 定义统一、可解析的 JSON 返回格式。
- 丰富搜索结果的来源和抓取元数据。
- 支持页面内容压缩、页内匹配、上下文行和结果数量限制。
- 对参数和上游执行失败使用 MCP tool error。

### 2.2 非目标

本次不新增以下 MCP 参数或独立能力：

- 域名白名单或黑名单
- 地理位置配置
- 时间过滤
- 图片搜索
- `web_fetch` 独立工具
- 旧版 `Title/URL/Summary` 纯文本返回格式

## 3. 对外 MCP 接口

工具名称保持为 `web_search`。`action` 默认值为 `search`。

概念接口如下，实际 MCP schema 必须将字段描述和默认值暴露给调用方：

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
) -> str:
    """Return one valid JSON object encoded as a string."""
```

### 3.1 Action 枚举

| action | 作用 |
|---|---|
| `search` | 搜索网页并返回多条来源结果 |
| `open_page` | 打开指定 URL，提取页面标题和正文 |
| `find_in_page` | 打开指定 URL，逐行查找模式并返回上下文 |

只接受小写枚举值。未知 action 必须抛出 MCP 参数错误。

### 3.2 参数规则

| 参数 | 适用 action | 类型 | 默认值 | 约束 |
|---|---|---:|---:|---|
| `action` | 全部 | string | `search` | `search`、`open_page`、`find_in_page` |
| `query` | `search` | string | 无 | 必填，去除首尾空白后不能为空 |
| `max_results` | `search` | integer | `5` | `1-30` |
| `url` | `open_page`、`find_in_page` | string | 无 | 必填，绝对 `http`/`https` URL |
| `max_chars` | `open_page` | integer | `20000` | `1-100000` |
| `pattern` | `find_in_page` | string | 无 | 必填，去除首尾空白后不能为空 |
| `match_type` | `find_in_page` | string | `literal` | `literal` 或 `regex` |
| `case_sensitive` | `find_in_page` | boolean | `false` | 控制大小写匹配 |
| `context_lines` | `find_in_page` | integer | `50` | `0-10000` |
| `max_matches` | `find_in_page` | integer | `50` | `1-1000` |

调用方传入当前 action 不适用的参数时，必须抛出 MCP 参数错误，不得静默忽略。

### 3.3 URL 校验

- URL 必须是绝对 URL。
- 仅允许 `http` 和 `https` scheme。
- URL 缺失、格式非法或使用其它 scheme 时，抛出 MCP 参数错误。

## 4. 统一返回约定

### 4.1 通用规则

- 成功调用返回一个 UTF-8 JSON 字符串，不返回 Markdown 代码围栏或额外前言。
- JSON 顶层必须包含 `action` 和 `status`。
- 正常业务状态使用 JSON 表示；参数错误和执行失败不包装为 JSON。
- 参数错误、鉴权失败、超时、页面打开失败、非法正则、上游非零退出和上游输出无法解析时，抛出 MCP tool error。

### 4.2 `search` 成功返回

```json
{
  "action": "search",
  "status": "completed",
  "query": "Model Context Protocol",
  "results": [
    {
      "rank": 1,
      "title": "Model Context Protocol",
      "url": "https://example.com/mcp",
      "domain": "example.com",
      "summary": "A short description of the result.",
      "snippet": "A relevant excerpt from the page.",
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

字段要求：

- `rank` 从 `1` 开始，按返回顺序递增。
- `url` 是单条结果的唯一必需来源字段。
- `title`、`summary`、`domain`、日期字段和 `snippet` 缺失时返回 `null`。
- `snippet` 单条最多 `1000` 个字符；发生截断时 `snippet_truncated` 为 `true`，否则为 `false`。
- `published_at` 和 `last_crawled_at` 能可靠解析时使用 ISO 8601；无法可靠解析时返回 `null`。
- `citation_id` 优先保留 Grok 上游的 `[web:N]` 标识；上游没有标识时，按当前响应顺序生成 `web:0`、`web:1` 等。本标识只在当前响应内有效。
- 缺少或非法 URL 的单条结果丢弃，不使整个搜索失败。
- 上游结果超过 `max_results` 时只返回前 `max_results` 条，并设置 `truncated: true`。
- `total_results` 优先使用上游报告的总数；上游无法提供总数时使用实际返回数量，并设置 `truncated: false`。

### 4.3 `search` 无结果返回

搜索没有命中时是正常业务结果，不抛错误：

```json
{
  "action": "search",
  "status": "no_results",
  "query": "query with no result",
  "results": [],
  "total_results": 0,
  "truncated": false,
  "message": "No results found."
}
```

### 4.4 `open_page` 返回

```json
{
  "action": "open_page",
  "status": "completed",
  "url": "https://example.com/docs",
  "title": "Example Documentation",
  "content": "Cleaned page content in Markdown.",
  "compressed": false,
  "original_chars": 12345,
  "returned_chars": 12345
}
```

要求：

- `content` 是页面清洗后的正文 Markdown，不仅是搜索摘要。
- 页面内容超过调用方指定的 `max_chars` 时，必须进行语义压缩，最终 `content` 不超过该值。
- 压缩结果必须设置 `compressed: true`；未压缩时为 `false`。
- `original_chars` 统计压缩前页面正文字符数，`returned_chars` 统计返回内容字符数。
- `title` 无法取得时返回 `null`。
- 内容压缩不得被调用方误认为完整原文；`compressed` 是必需的状态标记。

### 4.5 `find_in_page` 有匹配返回

```json
{
  "action": "find_in_page",
  "status": "completed",
  "url": "https://example.com/docs",
  "pattern": "Model Context Protocol",
  "match_type": "literal",
  "case_sensitive": false,
  "context_lines": 2,
  "matches": [
    {
      "line_number": 42,
      "text": "Model Context Protocol is an open protocol.",
      "match_count": 1,
      "context_before": [
        {
          "line_number": 40,
          "text": "## Introduction"
        }
      ],
      "context_after": [
        {
          "line_number": 43,
          "text": "It connects models with external tools."
        }
      ]
    }
  ],
  "total_matches": 1,
  "returned_matches": 1,
  "truncated": false
}
```

要求：

- 页面必须以未压缩的原始正文进行匹配。
- 行号从 `0` 开始。
- 正则按逐行执行，不支持跨多行匹配。
- `literal` 模式按普通字符串匹配；`regex` 模式按正则匹配。
- 默认大小写不敏感；`case_sensitive=true` 时大小写敏感。
- 同一行只生成一条记录。
- `match_count` 统计该行的非重叠命中次数；重叠正则命中不重复计数。
- `matches` 按原始行号升序返回。
- `context_before` 和 `context_after` 的元素均包含 `line_number` 与 `text`。
- 每个匹配项保留自己的上下文范围；相邻或重叠范围不合并。
- `context_lines=0` 时只返回命中行。
- `max_matches` 限制返回的匹配行记录数，而不是单行命中次数。
- `total_matches` 表示匹配行总数，`returned_matches` 表示实际返回的匹配行记录数。
- 匹配行总数超过 `max_matches` 时返回前 N 条，并设置 `truncated: true`。

### 4.6 `find_in_page` 无匹配返回

无匹配是正常业务结果：

```json
{
  "action": "find_in_page",
  "status": "no_matches",
  "url": "https://example.com/docs",
  "pattern": "not-found",
  "match_type": "literal",
  "case_sensitive": false,
  "context_lines": 50,
  "matches": [],
  "total_matches": 0,
  "returned_matches": 0,
  "truncated": false,
  "message": "No matches found."
}
```

## 5. 错误语义

失败通过 MCP tool error 抛出，不返回 `status: "error"` JSON。至少覆盖：

- 未知 `action`。
- 必填字段缺失或为空。
- action 不适用字段被传入。
- 参数类型错误或超出范围。
- 非绝对 URL、非 `http/https` URL。
- `regex` 模式下的非法正则表达式。
- 找不到 Grok CLI。
- Grok 未鉴权。
- Grok CLI 非零退出。
- 单次执行超过 `90` 秒。
- 上游输出不是可解析的预期 JSON。

单条搜索结果缺少可选元数据或 URL 非法时按第 4.2 节处理，不升级为整个请求错误。

## 6. 执行与兼容性要求

- 继续通过 Grok Build CLI 使用其内置联网能力，不在 MCP 服务器内实现搜索引擎或本地网页抓取器。
- `search` action 调用 Grok 的 web search 能力。
- `open_page` 和 `find_in_page` 使用 Grok 搜索链路中的页面打开/页内查找能力。
- 继续使用 `--no-auto-update` 和 `--disallowed-tools run_terminal_cmd` workaround。
- 三个 action 统一使用 `90` 秒单次超时，不自动重试。
- 继续支持 `GROK_CODE_XAI_API_KEY`、`XAI_API_KEY` 和宿主机 OAuth session。
- 继续支持 PATH 及现有候选路径中的 Grok 二进制定位。
- 现有 `web_search(query=..., max_results=...)` 调用方式继续有效，因为 `action` 默认为 `search`。
- 返回值格式升级为 JSON 字符串是新版本契约，不再承诺旧版纯文本格式兼容。

## 7. 验收标准

### 7.1 MCP schema

- `tools/list` 只暴露一个 `web_search` 工具。
- schema 暴露 `action` 枚举、所有 action 参数、默认值和约束。
- 现有只传 `query` 的调用会按 `search` 执行。

### 7.2 Search

- 有结果时返回合法 JSON，结果包含丰富来源字段。
- 无结果时返回 `status: "no_results"`，不抛工具错误。
- `max_results` 支持 `1-30`，并正确反映 `truncated` 和 `total_results`。
- 单条 snippet 不超过 `1000` 字符。
- 引用 ID 在当前响应内可追溯。

### 7.3 OpenPage

- 只接受绝对 `http/https` URL。
- 返回标题和清洗后的 Markdown 正文。
- `max_chars` 支持 `1-100000`，默认 `20000`。
- 超长内容压缩到调用方指定值以内，并正确设置字符统计和 `compressed`。

### 7.4 FindInPage

- 支持 literal 和 regex 两种逐行匹配。
- 默认大小写不敏感。
- 行号为 `0` 基准，结果按行号升序。
- 同一行只返回一条记录，并正确填写 `match_count`。
- 正确返回前后文；`context_lines=0` 只返回命中行。
- `max_matches` 支持 `1-1000`，超限时正确设置 `truncated`。
- 无匹配返回 `status: "no_matches"`，不抛工具错误。

### 7.5 错误与可靠性

- 参数错误、非法正则、鉴权失败、超时、上游失败和 JSON 解析失败均为 MCP tool error。
- 任一 action 超过 `90` 秒后终止子进程并返回明确错误。
- Grok 输出包含前言、代码围栏或无效内容时，不得向调用方返回非法 JSON。

## 8. 测试要求

至少覆盖以下测试类别：

- 默认 `action=search` 及旧调用兼容。
- 三个 action 的 MCP schema 和 action-specific 字段校验。
- `max_results`、`max_chars`、`context_lines`、`max_matches` 的边界值和越界值。
- literal、regex、大小写敏感/不敏感、非法正则。
- `context_lines=0`、多次命中同一行、重叠上下文和 `max_matches` 截断。
- `search` 无结果、`find_in_page` 无匹配。
- 搜索条目缺字段、非法 URL、日期转换和 snippet 截断。
- `open_page` 内容压缩和字符统计。
- CLI 找不到、鉴权失败、非零退出、超时和无效 JSON 输出。
