# Grok Build 内置 `web_search` 功能调研

> 调研日期：2026-07-17  
> 环境：Grok Build CLI **v0.2.102**  
> 范围：Grok Build 内置工具 `web_search` 的入参、返回结果、配置与执行路径  
> 主要来源：`~/.grok` 用户指南与 README、会话 transcript 实测、xAI 官方 Web Search 文档、本仓库 `mcp_grok_websearch` 包装实现

---

## 1. 一句话结论

Grok Build 的 `web_search` 是**内置只读联网工具**，用于获取实时网页信息。对 Agent 暴露的 function 入参很简单（`query` + 可选 `num_results`）；在启用 **backend search**（`supports_backend_search = true`）时，实际搜索由服务端托管执行，会话里记为 `backend_tool_call` / `WebSearch`，返回 **query + URL sources**，并在模型侧展开为带 `[web:N]` 引用 ID 的结果文本。

它与 Codex 的托管 `web_search` 类似（Responses API 服务端工具），但 Grok Build 同时保留了**明确的 Agent function schema**（`query` / `num_results`），并常与 `open_page` / `web_fetch` 等工具配合使用。

---

## 2. 在工具体系中的位置

| 工具 | 作用 | 默认 |
|------|------|------|
| `web_search` | 搜索网页，拿摘要/来源 | **默认启用** |
| `open_page` | 打开指定 URL，取页面正文 | 与搜索链路配合（backend 时可能记为 `web_search` 的 `open_page` action） |
| `open_page_with_find` | 打开 URL 并按正则抽取匹配行 | 同上 |
| `web_fetch` | 抓取 URL 并转 Markdown | **默认关闭**，需 `GROK_WEB_FETCH=1` |

文档描述（`~/.grok/README.md` / user-guide）：

> `web_search` — Search the web for up-to-date information  
> `web_fetch` — Fetch a specific URL and return its content as markdown

权限上：`web_search` 属于 **Read-Only Tools**，默认不弹审批（除非规则 / hook 拦截）。  
沙箱上：`web_search` / `web_fetch` / LLM API **始终可访问网络**，不受 `restrict_network` 子进程限制影响。

Hook 别名：`WebSearch` → `web_search`。

---

## 3. Agent 侧入参（function tool schema）

Agent 系统工具定义（Grok Build 注入给模型的 schema）为：

```json
{
  "name": "web_search",
  "description": "This action allows you to search the web. You can use search operators like site:reddit.com when needed.",
  "parameters": {
    "type": "object",
    "properties": {
      "query": {
        "type": "string",
        "description": "The search query to look up on the web."
      },
      "num_results": {
        "type": "integer",
        "description": "The number of results to return. It is optional, default 10, max is 30.",
        "default": 10,
        "minimum": 1,
        "maximum": 30
      }
    },
    "required": ["query"]
  }
}
```

### 3.1 字段说明

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|------|------|------|
| `query` | `string` | 是 | — | 搜索词。支持常见搜索运算符，如 `site:reddit.com`、`"exact phrase"` 等 |
| `num_results` | `integer` | 否 | `10` | 期望返回条数；范围 **1–30** |

### 3.2 调用示例

```json
{
  "name": "web_search",
  "arguments": {
    "query": "Model Context Protocol MCP 2025",
    "num_results": 3
  }
}
```

```json
{
  "name": "web_search",
  "arguments": {
    "query": "site:docs.x.ai web_search parameters"
  }
}
```

> **注意**：Agent schema **不**暴露域名白/黑名单、图片搜索等选项。这些属于底层 xAI Responses API / SDK 的工具配置（见第 7 节），Grok Build 当前 Agent 工具面只保证 `query` + `num_results`。

---

## 4. 执行路径：Backend Search vs 本地/代理路径

### 4.1 Backend Search（当前常见路径）

当 web_search 所用模型配置了：

```toml
[model.<id>]
supports_backend_search = true
```

且构建启用了 backend search 时，搜索在**服务端**完成（不依赖本地 shell/`curl`）。

会话 `updates.jsonl` 中可见：

**请求（tool_call）**

```json
{
  "sessionUpdate": "tool_call",
  "toolCallId": "ws_...._call-....-0",
  "title": "Web search:",
  "kind": "search",
  "status": "in_progress",
  "rawInput": {
    "variant": "WebSearch",
    "backend": true
  },
  "_meta": { "backend": true }
}
```

**完成（tool_call_update）**

```json
{
  "sessionUpdate": "tool_call_update",
  "toolCallId": "ws_...._call-....-0",
  "status": "completed",
  "title": "Web search:",
  "rawOutput": {
    "action": {
      "type": "search",
      "query": "Grok Build CLI web_search tool parameters",
      "sources": [
        { "type": "url", "url": "https://docs.x.ai/developers/tools/web-search" },
        { "type": "url", "url": "https://github.com/superagent-ai/grok-cli" }
      ]
    },
    "id": "ws_...._call-....-0",
    "status": "completed"
  }
}
```

`chat_history.jsonl` 对应项：

```json
{
  "type": "backend_tool_call",
  "kind": {
    "tool_type": "web_search",
    "action": {
      "type": "search",
      "query": "Model Context Protocol MCP 2025",
      "sources": [
        { "type": "url", "url": "https://modelcontextprotocol.io/specification/2025-06-18" },
        { "type": "url", "url": "https://blog.modelcontextprotocol.io/posts/2025-11-25-first-mcp-anniversary/" }
      ]
    },
    "id": "ws_....",
    "status": "completed"
  }
}
```

要点：

- toolCallId / id 前缀多为 **`ws_`**
- transcript 中的 **结构化输出**主要是 `action.query` + `action.sources[]`（URL 列表）
- `rawInput` 在 UI/ACP 层常只显示 `{ "variant": "WebSearch", "backend": true }`，query 出现在 **output 的 action** 中
- `num_results` 会约束结果规模，但 transcript 的 `sources` 条数以服务端实际返回为准

### 4.2 Backend action 类型（与搜索链路相关）

从 binary / 协议痕迹与实测会话可见，`web_search` 后端 action 不仅有 `search`，还可包含浏览类动作（与 Codex / Responses 的 `web_search_call` 类似）：

| `action.type` | 字段 | 含义 |
|---------------|------|------|
| `search` | `query`, `sources[]` | 网页搜索 |
| `open_page` | `url` | 打开页面 |
| `find_in_page` | `url`, `pattern` | 页内查找 |

本会话实测 `open_page` 示例（浏览 xAI 文档时）：

```json
{
  "type": "backend_tool_call",
  "kind": {
    "tool_type": "web_search",
    "action": {
      "type": "open_page",
      "url": "https://docs.x.ai/developers/tools/web-search"
    },
    "id": "ws_....",
    "status": "completed"
  }
}
```

Agent 工具层可能把 `open_page` / `open_page_with_find` 拆成独立 function 名，但在 backend transcript 中可统一挂在 `tool_type: "web_search"` 下。

### 4.3 非 backend / 自定义模型

若 `supports_backend_search` 未开启或模型不支持，Grok 可能：

1. 静默禁用 web search（自定义模型未正确登记时 README 明确警告），或  
2. 走其它路径（例如指定独立的 `web_search` 模型）。

官方说明：目标 endpoint 需支持 **Responses API 与 web search**。

---

## 5. 返回结果（分层说明）

`web_search` 的“返回”要分三层看：

### 5.1 会话 / ACP 层（审计用，偏结构化）

见第 4.1 节：`rawOutput.action`：

```ts
{
  action: {
    type: "search" | "open_page" | "find_in_page" | ...;
    query?: string;
    url?: string;
    pattern?: string;
    sources?: Array<{ type: "url"; url: string }>;
  };
  id: string;       // 常以 ws_ 开头
  status: "completed" | ...;
}
```

**特点**：`sources` 通常只有 URL，**不一定**含 title / snippet（title 常由后续模型文案或 agent-facing 结果补全）。

### 5.2 Agent 工具结果层（模型读到的内容）

当 Agent 调用 `web_search` 后，工具结果会以**多结果文本块**形式注入上下文。实测格式（本会话 live 调用）：

```text
[web:0] Web Search - xAI Docs - SpaceXAI - https://docs.x.ai/developers/tools/web-search
Published: May 27, 2026
Content: The Web Search tool enables Grok to search the web in real-time and browse web pages to find information. Web Search Parameters Parameter ...
---
Last crawled time: 2026-07-17 02:16:29
L118: }
L119: ]
L120: }'
L121: ```
L123: ---
L125: ## [Web Search Parameters](#web-search-parameters)
L127: | Parameter | Description |
L128: | --- | --- |
L129: | allowed_domains | Only search within specific domains (max 5) |
...

[web:1] superagent-ai/grok-cli: ... - https://github.com/superagent-ai/grok-cli
Content: ...
---
Last crawled time: ...
```

字段语义归纳：

| 片段 | 含义 |
|------|------|
| `[web:N]` | **引用 ID**，供最终回答做 inline citation |
| 标题行 | 页面/结果标题 + URL |
| `Published:` | 发布日期（若有） |
| `Content:` | 摘要或抓取片段 |
| `Last crawled time:` | 抓取/索引时间 |
| `Lxxx:` 行 | 页面正文/Markdown 片段（带行号），便于引用具体位置 |
| 结果之间 | 以 `---` 分隔 |

### 5.3 最终回答中的引用

系统要求：来自 web search / browse 的关键事实应使用 inline citation 组件，`citation_id` 对应工具结果中的 `[web:N]` / `[post:N]` 等编号。

形式概念上等价于：

```text
句子结束。render_inline_citation(citation_id=0)
```

用户侧渲染为可点击的来源标注。

### 5.4 与 `open_page` 结果的区别

| | `web_search` | `open_page` |
|--|--------------|-------------|
| 目标 | 多源检索 | 单 URL 全文（可截断） |
| 典型输出 | 多条 `[web:N]` + 摘要/片段 | 整页或行范围正文 |
| backend action | `search` | `open_page` |

---

## 6. 配置、CLI 与开关

### 6.1 指定 web_search 使用的模型

```toml
# ~/.grok/config.toml
[models]
default = "grok-4.5"
web_search = "grok-4.5"   # 或 "grok-4.20-multi-agent" 等
```

环境变量：

```bash
export GROK_WEB_SEARCH_MODEL="grok-4.20-multi-agent"
```

CLI（文档记载）：`--web-search-model <MODEL>`。

### 6.2 启用 Backend Search（推荐理解）

```toml
[models]
web_search = "my-custom-model"

[model.my-custom-model]
model = "my-custom-model"
supports_backend_search = true
# README 亦强调 web search 使用 Responses API：
# api_backend = "responses"
# base_url / api_key 按需配置
```

> 仅设置 `[models] web_search = "..."` 而没有对应 `[model.*]` 目录项时，**web search 可能被静默禁用**。

本机实测配置片段（脱敏示意）：

```toml
[models]
default = "grok-4.5"
web_search = "grok-4.5"

[model."grok-4.5"]
model = "grok-4.5"
api_backend = "responses"
supports_backend_search = true
```

### 6.3 关闭 / 限制

| 方式 | 效果 |
|------|------|
| `grok --disable-web-search` | 禁用 web search **与** web fetch |
| `grok --disallowed-tools web_search` | 从工具集移除 `web_search` |
| `grok --disallowed-tools web_search,web_fetch` | 移除搜索与抓取 |
| agent profile `disallowedTools: [web_search]` | 子 Agent / profile 级禁用 |
| permission deny 规则 `WebSearch` / `websearch` | 保留工具但拒绝执行 |

示例：

```bash
grok -p "Review this code" --disallowed-tools "web_search,web_fetch,search_replace"
```

### 6.4 相关但不属于 `web_search` 入参

| 配置 / 工具 | 说明 |
|-------------|------|
| `GROK_WEB_FETCH=1` | 启用 `web_fetch` |
| `web_fetch` 的 `allowed_domains` | 抓取域名白名单（与搜索 filters 不同） |
| sandbox profile | 不阻断 in-process 的 `web_search` 网络 |

---

## 7. 底层 xAI API（对照，非 Grok Build Agent schema）

xAI 官方文档 [Web Search](https://docs.x.ai/developers/tools/web-search) 描述的是 **Responses API / xAI SDK** 层工具，Grok Build backend search 与之同源。

### 7.1 声明工具

```json
{
  "tools": [
    { "type": "web_search" }
  ]
}
```

### 7.2 API 级参数（配置工具行为，不是模型 function arguments）

| 参数 | 说明 |
|------|------|
| `allowed_domains` | 仅搜索这些域名（最多 **5**） |
| `excluded_domains` | 排除这些域名（最多 **5**） |
| `enable_image_understanding` | 搜索过程中启用看图（`view_image`） |
| `enable_image_search` | 启用图片搜索，结果可嵌入 Markdown 图片 |

注意：`allowed_domains` 与 `excluded_domains` **不能同时设置**。

Responses API 形态示例：

```json
{
  "type": "web_search",
  "filters": {
    "allowed_domains": ["grokipedia.com"]
  },
  "enable_image_understanding": true,
  "enable_image_search": false
}
```

### 7.3 引用

官方要求从 `response.citations`（或 SDK 的 sources）读取引用；Grok Build 则映射为 `[web:N]` + inline citation 组件。详见 [Citations](https://docs.x.ai/developers/tools/citations)。

---

## 8. 与 Codex 内置 `web_search` 的对比

| 维度 | Grok Build | Codex CLI |
|------|------------|-----------|
| 工具形态 | 内置 function + 可选 backend hosted | Responses 托管工具为主 |
| 模型可见 schema | 有：`query`, `num_results` | 通常无本地 JSON arguments schema |
| CLI 开关 | `--disable-web-search`；模型侧 `[models] web_search` | `web_search=cached\|live\|indexed\|disabled`；`--search` 开 live |
| 结果 ID | `ws_...` | `ws_...` |
| 结构化 action | `search` / `open_page` / `find_in_page` | 同族 |
| 域名过滤 | API/SDK 有；Agent schema 未暴露 | `filters.allowed_domains` 等可配置 |
| 配套抓取 | `web_fetch`（默认关）、`open_page` | 多靠 `open_page` action / 其它工具 |

仓库内另有 Codex 专项文档：[`codex-web_search-research.md`](./codex-web_search-research.md)。

---

## 9. 本仓库 MCP 包装（`mcp-grok-websearch`）

`src/mcp_grok_websearch/server.py` **不直接实现搜索引擎**，而是 headless 调用 `grok` CLI，让 Grok 使用内置 `web_search` 再格式化输出。

### 9.1 MCP 工具入参

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `query` | `str` | 必填 | 搜索词 |
| `max_results` | `int` | `5` | 夹紧到 **1–20**（与 Grok 内置 max 30 不同） |

### 9.2 实现要点

- 命令大致为：  
  `grok --no-auto-update --disallowed-tools run_terminal_cmd --output-format plain --max-turns 5 -p "<prompt>"`
- Prompt 强制模型 `Use web_search` 并按固定模板输出：

```text
Title: <title>
URL: <url>
Summary: <one or two sentence description>
---
```

- 超时 90s；依赖本机 `grok` 与登录/`GROK_CODE_XAI_API_KEY`

因此：**MCP 层的“返回结果”是模型二次整理后的文本**，不是原始 `sources` JSON。若要拿原始 `action.sources`，应读 Grok session 的 `updates.jsonl` / `chat_history.jsonl`。

---

## 10. 实测样例汇总

### 10.1 搜索 “Model Context Protocol MCP 2025”（backend）

`sources`（3 条）：

1. `https://blog.modelcontextprotocol.io/posts/2025-11-25-first-mcp-anniversary/`
2. `https://modelcontextprotocol.io/specification/2025-06-18`
3. `https://www.preprints.org/manuscript/202504.0245`

模型最终回答补全了 title，与 sources URL 对应。

### 10.2 搜索 “Codex app features pricing availability 2025”（要求 8 条）

`sources` 返回约 8 个 URL（openai.com、developers.openai.com、第三方评测与视频等），说明 **结果条数可随请求意图变化**，但 backend 侧仍以 URL 列表为主。

### 10.3 本调研会话 live `web_search`

- 查询：`Grok Build CLI web_search tool parameters`
- Agent 结果：多条 `[web:0]`… 含标题、URL、Content 摘要、Last crawled time、部分正文行
- transcript：`action.type=search` + 10 个 `sources` URL
- 随后 `open_page` 打开 `https://docs.x.ai/developers/tools/web-search` 获取完整参数表

---

## 11. 数据流小结

```
用户 / Agent 决定需要联网信息
        │
        ▼
Agent function call:
  web_search({ query, num_results? })
        │
        ├─ supports_backend_search = true ──► 服务端 Responses web_search
        │         rawInput: { variant: WebSearch, backend: true }
        │         rawOutput.action: { type: search, query, sources[{url}] }
        │         id: ws_...
        │
        └─ (其它路径) ──► 独立 web_search 模型 / 失败静默禁用
                │
                ▼
注入 Agent 上下文的工具结果:
  [web:0] title - url
  Content / Published / Last crawled / Lxxx 片段
  ...
                │
                ▼
模型生成最终回答 + inline citation([web:N])
                │
                ▼
可选：open_page / web_fetch 深挖单页
```

---

## 12. 能力与限制（实践向）

| 能力 | 现状 |
|------|------|
| 默认可用 | 是（除非 `--disable-web-search` / deny） |
| 入参 | `query` 必填；`num_results` 1–30，默认 10 |
| 搜索运算符 | 支持（如 `site:`） |
| Backend 托管 | `supports_backend_search = true` 时 |
| 结构化 sources | URL 列表；title/snippet 在 agent 结果或模型文案中 |
| 引用 | `[web:N]` + inline citation |
| 域名过滤 | xAI API 支持；**Grok Build Agent schema 未暴露** |
| 图片搜索 / 看图 | API 参数有；Agent 工具面未直接暴露 |
| 登录态站点 | 不支持 |
| 审批 | 默认只读免确认 |
| 沙箱 | in-process 搜索始终可联网 |
| 配套全文 | `open_page` / 可选 `web_fetch` |

---

## 13. 配置与调用速查

```toml
# ~/.grok/config.toml
[models]
default = "grok-4.5"
web_search = "grok-4.5"

[model."grok-4.5"]
model = "grok-4.5"
api_backend = "responses"
supports_backend_search = true
```

```bash
# 正常使用（TUI / headless 均可）
grok -p "Search latest MCP spec and summarize with sources"

# 关掉搜索
grok --disable-web-search -p "..."
grok -p "..." --disallowed-tools web_search

# 换搜索模型
export GROK_WEB_SEARCH_MODEL="grok-4.20-multi-agent"
```

Agent 调用：

```json
{ "query": "your search terms", "num_results": 10 }
```

期望理解的返回：

1. **transcript**：`action.sources[].url`  
2. **模型上下文**：`[web:N] title - url` + Content/片段  
3. **用户可见回答**：叙述 + 引用标注  

---

## 14. 参考资料

| 资源 | 内容 |
|------|------|
| `~/.grok/README.md` — Built-in Tools / Web search model | 工具列表、模型配置、静默禁用警告 |
| `~/.grok/docs/user-guide/05-configuration.md` | `[models] web_search` |
| `~/.grok/docs/user-guide/11-custom-models.md` | `supports_backend_search` |
| `~/.grok/docs/user-guide/14-headless-mode.md` | `--disallowed-tools` / `--disable-web-search` |
| `~/.grok/docs/user-guide/18-sandbox.md` | 网络与 in-process 搜索 |
| `~/.grok/docs/user-guide/22-permissions-and-safety.md` | 只读工具、`WebSearch` 规则名 |
| `~/.grok/docs/user-guide/10-hooks.md` | `WebSearch` → `web_search` 别名 |
| [xAI Web Search 文档](https://docs.x.ai/developers/tools/web-search) | API 参数、domains、image search |
| 会话目录 `~/.grok/sessions/.../updates.jsonl` | 实测 rawInput / rawOutput |
| `src/mcp_grok_websearch/server.py` | 经 CLI 包装的 MCP 工具 |
| [`codex-web_search-research.md`](./codex-web_search-research.md) | Codex 对照调研 |

---

## 15. 总结

1. **入参（Agent）**：仅 `query`（必填）与 `num_results`（1–30，默认 10）。  
2. **返回（会话）**：backend 下为 `action: { type: "search", query, sources: [{type:"url", url}] }`，id 常以 `ws_` 开头。  
3. **返回（模型）**：带 `[web:N]` 的多结果文本（标题、URL、摘要、爬取时间、正文片段）。  
4. **配置关键**：`[models] web_search` + 对应 `[model.*]`，backend 需 `supports_backend_search = true`。  
5. **关闭方式**：`--disable-web-search` 或 `--disallowed-tools web_search`。  
6. **API 层额外能力**（域名过滤、图片搜索等）存在于 xAI SDK/Responses，但**未直接出现在 Grok Build Agent 的 function schema 中**。

文档版本与 CLI 行为可能随 Grok Build 升级变化；以当前安装版本（本文为 **0.2.102**）与会话实测为准。
