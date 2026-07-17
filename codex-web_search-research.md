# Codex 内置 `web_search` 工具调研

> 调研日期：2026-07-17  
> 范围：OpenAI Codex CLI / harness 内置的 Responses API 托管工具 `web_search`  
> 主要来源：官方文档、`openai/codex` 源码与单测、社区实践笔记

---

## 1. 本质：不是本地 function tool

Codex 的 `web_search` **不是**像 `shell` / `update_plan` 那样由 Codex 本地执行的 function tool，而是 **Responses API 托管工具（hosted tool）**。

- Codex 只在请求的 `tools[]` 里声明该工具
- **查询、抓取、结果回填都由 OpenAI 服务端完成**
- 本地 agent 看到的是 `web_search_call` 输出项，而不是 `function_call` + `function_call_output` 往返

因此 Zed 等集成方会发现它“只有 `type`/`name`，没有 parameters schema”——这是设计如此，不是 bug。

---

## 2. 工具定义（发给 Responses API 的 `tools[]` 入参）

源码 `ToolSpec::WebSearch` 序列化后形态：

```json
{
  "type": "web_search",
  "external_web_access": false,
  "indexed_web_access": true,
  "search_context_size": "high",
  "filters": {
    "allowed_domains": ["example.com"]
  },
  "user_location": {
    "type": "approximate",
    "country": "US",
    "city": "New York",
    "timezone": "America/New_York"
  },
  "search_content_types": ["text"]
}
```

### 2.1 字段说明

| 字段 | 类型 | 含义 | Codex 如何设置 |
|------|------|------|----------------|
| `type` | `"web_search"` | 固定 | 始终 |
| `external_web_access` | `bool?` | `false`=仅缓存索引；`true`=允许 live 抓取 | 由 `web_search` 模式决定 |
| `indexed_web_access` | `bool?` | live 时是否限制为索引内 URL | `indexed` 模式为 `true` |
| `search_context_size` | `"low" \| "medium" \| "high"?` | 搜索结果注入模型的上下文量 | `[tools.web_search]` |
| `filters.allowed_domains` | `string[]?` | 域名白名单（最多约 100，无 `https://` 前缀） | `[tools.web_search]` |
| `user_location` | object? | 近似地理位置，影响结果本地化 | `[tools.web_search]` |
| `search_content_types` | `string[]?` | 如 `["image","text"]` | API 支持；Codex 配置面较弱 |

**注意**：这是 **客户端/配置侧** 控制工具行为的参数，**不是**模型调用时填的 JSON arguments。

### 2.2 模式 → 工具字段映射

| `config.toml` / 行为 | `external_web_access` | `indexed_web_access` |
|----------------------|----------------------|----------------------|
| `web_search = "cached"`（默认） | `false` | 不设 |
| `web_search = "live"`（等同 `--search`） | `true` | 不设 |
| `web_search = "indexed"` | `true` | `true` |
| `web_search = "disabled"` | **不注入** `web_search` 工具 | — |
| full access / `--yolo` / `PermissionProfile::Disabled` | 倾向升级为 live（`true`） | — |

官方文档与单测一致：cached 默认；`--search` / full access 切 live。

### 2.3 配置示例（`~/.codex/config.toml`）

```toml
web_search = "live"   # cached | indexed | live | disabled

[tools.web_search]
context_size = "high"
allowed_domains = ["example.com"]
location = { country = "US", city = "New York", timezone = "America/New_York" }
```

单测断言最终请求体为：

```json
{
  "type": "web_search",
  "external_web_access": true,
  "search_context_size": "high",
  "filters": {
    "allowed_domains": ["example.com"]
  },
  "user_location": {
    "type": "approximate",
    "country": "US",
    "city": "New York",
    "timezone": "America/New_York"
  }
}
```

当前 Codex 的 `filters` **只转发 `allowed_domains`**，尚未暴露 Responses API 的 `blocked_domains`。

### 2.4 源码中的 `ToolSpec` 定义

```rust
// codex-rs/tools/src/tool_spec.rs
#[serde(rename = "web_search")]
WebSearch {
    #[serde(skip_serializing_if = "Option::is_none")]
    external_web_access: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    indexed_web_access: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    filters: Option<ResponsesApiWebSearchFilters>,
    #[serde(skip_serializing_if = "Option::is_none")]
    user_location: Option<ResponsesApiWebSearchUserLocation>,
    #[serde(skip_serializing_if = "Option::is_none")]
    search_context_size: Option<WebSearchContextSize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    search_content_types: Option<Vec<String>>,
},
```

`ResponsesApiWebSearchFilters` 目前仅含：

```rust
pub struct ResponsesApiWebSearchFilters {
    pub allowed_domains: Option<Vec<String>>,
}
```

---

## 3. CLI：`--search`（不是 `--web_search`）

CLI 结构体字段名是 `web_search`，**flag 名是 `--search`**：

```rust
// codex-rs/tui/src/cli.rs
/// Enable live web search. When enabled, the native Responses `web_search`
/// tool is available to the model (no per‑call approval).
#[arg(long = "search", default_value_t = false)]
pub web_search: bool,
```

用法：

```bash
codex --search "React 19 breaking changes"
# 等价于本次 session 把 web_search 设为 live
```

遗留方式（已 deprecated，仍可能映射）：

| 遗留配置 / 命令 | 映射到 |
|-----------------|--------|
| `[features] web_search_request = true` | live |
| `[features] web_search_cached = true` | cached |
| `codex --enable web_search_request` | live |

优先使用顶层：

```toml
web_search = "cached" | "indexed" | "live" | "disabled"
```

---

## 4. 模型侧“调用”与返回形式

### 4.1 不是普通 function call

模型不会输出类似：

```json
{ "name": "web_search", "arguments": "{\"query\":\"...\"}" }
```

而是服务端生成 **`web_search_call` output item**（id 前缀通常为 `ws_`）。

### 4.2 返回结构（Responses API / transcript）

```json
[
  {
    "type": "web_search_call",
    "id": "ws_67c9fa0502748190b7dd390736892e100be649c1a5ff9609",
    "status": "completed",
    "action": {
      "type": "search",
      "query": "latest news about AI"
    }
  },
  {
    "id": "msg_...",
    "type": "message",
    "role": "assistant",
    "content": [
      {
        "type": "output_text",
        "text": "On March 6, 2025, several news...",
        "annotations": [
          {
            "type": "url_citation",
            "start_index": 2606,
            "end_index": 2758,
            "url": "https://...",
            "title": "Title..."
          }
        ]
      }
    ]
  }
]
```

### 4.3 `action` 三种类型（Codex 协议 `WebSearchAction`）

```rust
// codex-rs/protocol/src/models.rs
pub enum WebSearchAction {
    Search {
        query: Option<String>,       // 单 query
        queries: Option<Vec<String>>, // 多 query 批量
    },
    OpenPage {
        url: Option<String>,         // reasoning 模型打开页面
    },
    FindInPage {
        url: Option<String>,
        pattern: Option<String>,     // 页内查找
    },
    Other,
}
```

真实 transcript 示例：

```json
{
  "type": "web_search_call",
  "status": "completed",
  "action": {
    "type": "search",
    "queries": [
      "earendil-works pi-mono GitHub pi coding agent",
      "github earendil-works pi-mono"
    ]
  }
}
```

计费/语义上：通常只有 `action.type == "search"` 算搜索调用；`open_page` / `find_in_page` 是推理链中的可观测动作。

### 4.4 Codex 本地事件 / app-server 展示

协议事件：

```rust
WebSearchBegin { call_id }

WebSearchEnd {
    call_id,
    query,                         // 展示用摘要 query
    action: WebSearchAction,
    results: Option<Vec<Value>>,   // 可选结构化结果（standalone 路径）
}
```

扩展 item（camelCase，app-server / extension 边界）：

```json
{
  "id": "...",
  "query": "...",
  "action": { "type": "search", "queries": ["..."] },
  "results": [ /* opaque JSON，便于向前兼容新字段 */ ]
}
```

`codex exec --json` / session transcript 里会以 `web_search` 相关 item 出现，便于审计“搜了什么”。

### 4.5 可选 include：sources / raw results

Responses API 还可请求：

| include | 作用 |
|---------|------|
| `web_search_call.action.sources` | 模型实际查阅的完整 URL 列表（常多于 inline citation） |
| `web_search_call.results` | 原始搜索结果（含 image_result 等） |

这些是 API 能力；Codex 默认 transcript 主要暴露 call + citation 文本。

---

## 5. 与 shell 等工具的对比

| 维度 | `web_search` | `shell` / MCP tools |
|------|--------------|---------------------|
| 定义形态 | `{ "type": "web_search", ... }` | `{ "type": "function", "name", "parameters" }` |
| 谁执行 | OpenAI 托管 | Codex 本地 / MCP |
| 模型入参 | 无本地 JSON schema；服务端内部决定 query | 明确 JSON arguments |
| 结果回填 | `web_search_call` + 带 citation 的 message | `function_call_output` |
| 是否受 sandbox 限制 | 搜索走 OpenAI API，**不等于** shell 能 `curl` 任意 URL | 受 sandbox / 审批约束 |
| 默认内容形态 | 摘要/片段 + 引用 | 完整命令输出 |

`--search` 只启用托管搜索，**不会**给 sandbox 开任意出站网络。

---

## 6. 能力与限制（实践向）

| 能力 | 现状 |
|------|------|
| 默认开启 | 是，`cached` |
| Live 实时 | `web_search = "live"` 或 `codex --search` |
| 域名白名单 | `[tools.web_search] allowed_domains` |
| 地理位置 | `location` / `user_location` |
| 上下文大小 | `context_size` low / medium / high |
| 多 query | `action.queries` 数组（社区称单次约 4 条上限） |
| 全文抓取 | 默认片段为主；reasoning 可用 `open_page` / `find_in_page` |
| 时间过滤 | 配置面基本没有 |
| `blocked_domains` | API 有，Codex 暂未暴露 |
| 登录态页面 | 不支持 |

**注意**：`cached` 模式用的是 OpenAI 维护的预索引，**可能偏旧**；需要最新 changelog / release notes 时用 live。

---

## 7. 数据流小结

```
用户 / config: web_search = cached|live|indexed|disabled
        + 可选 [tools.web_search] {context_size, allowed_domains, location}
        + CLI --search → live
                │
                ▼
Codex 构造 tools[]:
  { type: "web_search",
    external_web_access,
    indexed_web_access?,
    search_context_size?,
    filters?,
    user_location? }
                │
                ▼
Responses API（模型自主决定是否搜索）
                │
                ▼
output:
  web_search_call {
    id, status,
    action: search | open_page | find_in_page
  }
  message { text + url_citation annotations }
                │
                ▼
Codex TUI / transcript:
  WebSearchBegin / WebSearchEnd 或 web_search item
```

---

## 8. 配置速查

### 8.1 顶层模式

```toml
# ~/.codex/config.toml
web_search = "cached"   # 默认：OpenAI 预索引缓存
# web_search = "indexed"  # 允许外部访问，但限制在索引门控内
# web_search = "live"     # 实时抓取（同 --search）
# web_search = "disabled" # 关闭工具
```

### 8.2 工具细项

```toml
[tools.web_search]
context_size = "high"                    # low | medium | high
allowed_domains = ["docs.python.org"]    # 无 scheme
location = {
  country = "US",
  region = "WA",
  city = "Seattle",
  timezone = "America/Los_Angeles"
}
```

### 8.3 CLI

```bash
codex --search "check latest API for ..."
codex --yolo "..."   # full access 时 web search 也倾向 live
```

### 8.4 遗留 feature flags（不推荐新配置）

```toml
[features]
# web_search = true              # deprecated
# web_search_cached = true       # deprecated → cached
# web_search_request = true      # deprecated → live
```

---

## 9. 关键源码与文档

| 资源 | 内容 |
|------|------|
| [Web search API 指南](https://developers.openai.com/api/docs/guides/tools-web-search) | 返回格式、citation、filters、live access |
| [Codex Config basics](https://developers.openai.com/codex/config-basic) | `web_search` 四模式 |
| `codex-rs/tools/src/tool_spec.rs` | `ToolSpec::WebSearch` 字段 |
| `codex-rs/core/tests/suite/web_search.rs` | 模式与 config 转发单测 |
| `codex-rs/protocol/src/models.rs` | `WebSearchAction` / `WebSearchCall` |
| `codex-rs/protocol/src/config_types.rs` | `WebSearchMode` / `WebSearchConfig` |
| `codex-rs/tui/src/cli.rs` | `--search` → live |
| `codex-rs/core/src/web_search.rs` | action 展示摘要工具函数 |
| `codex-rs/ext/items/src/web_search.rs` | app-server `WebSearchItem` |
| [Unrolling the Codex agent loop](https://openai.com/index/unrolling-the-codex-agent-loop/) | tools 列表中的 `web_search` 示例 |

---

## 10. 一句话总结

Codex 内置 `web_search` 是 **Responses API 托管工具**：

- **配置入参**控制 `external_web_access` / 域名 / 上下文大小 / 地理位置等
- **模型侧无本地 JSON 入参 schema**
- **返回**是 `web_search_call`（含 `search` / `open_page` / `find_in_page` action）+ 带 `url_citation` 的 assistant message
- CLI 用 **`codex --search`** 打开 live，而不是 `--web_search`
