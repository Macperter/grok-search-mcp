# grok-search-mcp

本项目提供一个本地 `stdio` MCP server，通过 `grok` headless 模式调用内置 `web_search`，并返回摘要和结构化结果。

## 用法

```bash
uv run python -m grok_search_mcp
```

## Grok 注册

```toml
[mcp_servers.grok-search]
command = "uv"
args = ["run", "python", "-m", "grok_search_mcp"]
enabled = true
startup_timeout_sec = 30
tool_timeout_sec = 600
```

## 工具

- `web_search`
- `web_search_raw`

