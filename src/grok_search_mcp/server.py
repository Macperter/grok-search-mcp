from __future__ import annotations

import json
import sys
from typing import Any

from .core import (
    GrokSearchError,
    normalize_search_request,
    response_to_dict,
    run_grok_search,
)

SERVER_NAME = "grok-search-mcp"
SERVER_VERSION = "0.1.0"


def _jsonrpc_result(result_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": result_id, "result": result}


def _jsonrpc_error(result_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": result_id, "error": {"code": code, "message": message}}


def _tool_text(content: str, structured: dict[str, Any] | None = None, is_error: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": content}],
    }
    if structured is not None:
        result["structuredContent"] = structured
    if is_error:
        result["isError"] = True
    return result


def _tool_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
            "language": {"type": "string"},
            "freshness": {"type": "string"},
            "site": {"type": "string"},
            "domains_include": {"type": "array", "items": {"type": "string"}},
            "domains_exclude": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["query"],
        "additionalProperties": False,
    }


def _tools_list() -> dict[str, Any]:
    schema = _tool_schema()
    return {
        "tools": [
            {
                "name": "web_search",
                "description": "Search the web through Grok Build CLI and return a concise summary plus structured results.",
                "inputSchema": schema,
            },
            {
                "name": "web_search_raw",
                "description": "Return the raw Grok Build CLI response for debugging.",
                "inputSchema": schema,
            },
        ]
    }


def _call_search(arguments: dict[str, Any], raw: bool = False) -> dict[str, Any]:
    request = normalize_search_request(arguments)
    response = run_grok_search(request)
    structured = response_to_dict(response)
    if raw:
        raw_text = json.dumps(response.raw, ensure_ascii=False, indent=2)
        return _tool_text(raw_text, structured=response.raw)
    summary_text = response.summary or "No summary returned."
    details = {
        "summary": response.summary,
        "results": structured["results"],
    }
    if response.raw.get("sessionId"):
        details["sessionId"] = response.raw.get("sessionId")
    if response.raw.get("requestId"):
        details["requestId"] = response.raw.get("requestId")
    return _tool_text(summary_text, structured=details)


def handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    request_id = message.get("id")
    params = message.get("params") or {}

    if request_id is None:
        return None

    if method == "initialize":
        protocol_version = params.get("protocolVersion") or "2024-11-05"
        return _jsonrpc_result(
            request_id,
            {
                "protocolVersion": protocol_version,
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {},
                    "prompts": {},
                },
            },
        )

    if method == "tools/list":
        return _jsonrpc_result(request_id, _tools_list())

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            if name == "web_search":
                return _jsonrpc_result(request_id, _call_search(arguments, raw=False))
            if name == "web_search_raw":
                return _jsonrpc_result(request_id, _call_search(arguments, raw=True))
            return _jsonrpc_result(request_id, _tool_text(f"Unknown tool: {name}", is_error=True))
        except GrokSearchError as exc:
            return _jsonrpc_result(request_id, _tool_text(str(exc), is_error=True))

    if method in {"resources/list", "prompts/list"}:
        return _jsonrpc_result(request_id, {method.split("/")[0]: []})

    if method == "ping":
        return _jsonrpc_result(request_id, {})

    if method == "shutdown":
        return _jsonrpc_result(request_id, None)

    return _jsonrpc_error(request_id, -32601, f"Method not found: {method}")


def _read_message() -> dict[str, Any] | None:
    line = sys.stdin.buffer.readline()
    if not line:
        return None
    stripped = line.strip()
    if not stripped:
        return _read_message()
    if stripped.startswith(b"{"):
        return json.loads(stripped.decode("utf-8"))

    headers: dict[str, str] = {}
    header_line = stripped.decode("utf-8", "replace")
    while True:
        if not header_line:
            break
        key, value = header_line.split(":", 1)
        headers[key.strip().lower()] = value.strip()
        header_line = sys.stdin.buffer.readline().decode("utf-8", "replace").strip()
        if not header_line:
            break
    content_length = int(headers["content-length"])
    body = sys.stdin.buffer.read(content_length)
    return json.loads(body.decode("utf-8"))


def _write_message(message: dict[str, Any]) -> None:
    data = json.dumps(message, ensure_ascii=False).encode("utf-8")
    header = f"Content-Length: {len(data)}\r\n\r\n".encode("utf-8")
    sys.stdout.buffer.write(header)
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def main() -> None:
    while True:
        message = _read_message()
        if message is None:
            return
        if message.get("method") == "exit":
            return
        response = handle_message(message)
        if response is not None:
            _write_message(response)


if __name__ == "__main__":
    main()
