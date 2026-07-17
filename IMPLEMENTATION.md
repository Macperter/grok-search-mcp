# mcp-grok-websearch 实现文档

## 项目概述

`mcp-grok-websearch` 是一个 MCP（Model Context Protocol）服务器，将 [Grok Build CLI](https://x.ai/cli) 内置的 `web_search` 能力封装为标准 MCP 工具，供 Codex、Claude Desktop、Cursor 等任意 MCP 兼容 Agent 调用。

---

## 技术栈

| 组件 | 版本/说明 |
|---|---|
| Python | ≥ 3.10 |
| MCP SDK | `mcp[cli]` ≥ 1.9.0（FastMCP） |
| Grok Build CLI | 0.2.93（本机路径 `/home/imt/mybin/grok`） |
| 包管理 | `uv` 0.11.25 + `hatchling` |
| 传输协议 | stdio（标准 MCP 传输，兼容 `uvx`） |

---

## 项目结构

```
grok_search_mcp/
├── src/
│   └── mcp_grok_websearch/
│       ├── __init__.py          # 版本号声明
│       └── server.py            # MCP server 核心实现
├── pyproject.toml               # 构建配置 + 依赖声明
├── README.md                    # 用户文档
├── uv.lock                      # 锁定依赖版本
└── dist/
    ├── mcp_grok_websearch-0.1.0.tar.gz
    └── mcp_grok_websearch-0.1.0-py3-none-any.whl
```

---

## 已完成功能

### 1. `web_search` MCP 工具

**接口签名：**
```python
async def web_search(query: str, max_results: int = 5) -> str
```

**参数：**
- `query`（必填）：搜索关键词
- `max_results`（可选，默认 5，范围 1–20）：返回结果数量

**返回格式（每条结果以 `---` 分隔）：**
```
Title: <标题>
URL: <链接>
Summary: <一到两句描述>
---
```

### 2. grok CLI 调用机制

底层通过 `asyncio.create_subprocess_exec` 异步调用：

```bash
grok \
  --no-auto-update \
  --disallowed-tools run_terminal_cmd \
  --output-format plain \
  --max-turns 5 \
  -p "<prompt>"
```

**关键设计决策：**
- `--no-auto-update`：禁止后台更新检查，防止干扰脚本输出
- `--disallowed-tools run_terminal_cmd`：规避 grok ≤ 0.2.93 的已知 bug（`auto_background_on_timeout requires enabled_background to be true`），不加此参数时无头模式会崩溃
- `--output-format plain`：返回纯文本，便于解析
- `--max-turns 5`：限制模型轮数，避免无限循环
- 输出前言过滤：截取从第一个 `Title:` 开始的内容，去除 grok 有时自动添加的对话前言

### 3. 鉴权（两者兼容）

优先级顺序：
1. 读取环境变量 `GROK_CODE_XAI_API_KEY` 或 `XAI_API_KEY`，注入子进程环境
2. 若无 Key，复用宿主机已有的 `grok login` OAuth session

### 4. grok 二进制定位

按优先级依次查找：
1. `PATH`（`shutil.which("grok")`）
2. `~/mybin/grok`
3. `~/.local/bin/grok`
4. `~/bin/grok`
5. `/usr/local/bin/grok`
6. `/usr/bin/grok`

找不到时抛出有提示信息的 `FileNotFoundError`。

### 5. 超时与错误处理

- 调用超时：90 秒（`asyncio.wait_for`），超时后 kill 子进程并抛出 `RuntimeError`
- 鉴权失败检测：stderr 中含 `sign in` / `login` / `auth` 时，返回明确的鉴权提示
- 非零退出码：返回 grok stderr 内容

### 6. MCP stdio 协议

服务器通过标准 JSON-RPC over stdio 工作，符合 MCP 2024-11-05 规范：

```
initialize → serverInfo + capabilities
notifications/initialized
tools/list → [web_search schema]
tools/call → search results
```

### 7. PyPI 打包

- `pyproject.toml` 使用 `hatchling` 构建后端
- 入口点：`mcp-grok-websearch = "mcp_grok_websearch.server:main"`
- 支持 `uvx mcp-grok-websearch` 直接运行，无需手动安装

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
# 安装 twine
uv tool install twine

# 上传到 PyPI（需要 PyPI 账号和 API token）
uvx twine upload dist/*
```

---

## 已知限制

- 依赖本机安装的 grok Build CLI，不能脱离 grok 独立运行
- grok ≤ 0.2.93 存在 `run_terminal_cmd` 无头模式 bug，通过 `--disallowed-tools` 规避；后续版本修复后可移除该 workaround
- 搜索结果质量取决于 grok 模型及 web_search 工具的实时能力
