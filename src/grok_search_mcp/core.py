from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SearchRequest:
    query: str
    max_results: int = 5
    language: str = ""
    freshness: str = ""
    site: str = ""
    domains_include: tuple[str, ...] = field(default_factory=tuple)
    domains_exclude: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    source: str = ""
    published_at: str = ""


@dataclass(frozen=True)
class SearchResponse:
    summary: str
    results: tuple[SearchResult, ...]
    raw: dict[str, Any]


class GrokSearchError(RuntimeError):
    pass


def normalize_search_request(arguments: dict[str, Any]) -> SearchRequest:
    query = str(arguments.get("query", "")).strip()
    if not query:
        raise GrokSearchError("`query` is required.")

    max_results = arguments.get("max_results", 5)
    try:
        max_results = int(max_results or 5)
    except (TypeError, ValueError) as exc:
        raise GrokSearchError("`max_results` must be an integer.") from exc
    if max_results < 1:
        raise GrokSearchError("`max_results` must be at least 1.")
    if max_results > 10:
        max_results = 10

    def _clean_text(value: Any) -> str:
        return str(value).strip() if value is not None else ""

    def _clean_list(value: Any) -> tuple[str, ...]:
        if not value:
            return ()
        if not isinstance(value, (list, tuple)):
            raise GrokSearchError("Domain filters must be arrays of strings.")
        items = tuple(str(item).strip() for item in value if str(item).strip())
        return items

    return SearchRequest(
        query=query,
        max_results=max_results,
        language=_clean_text(arguments.get("language")),
        freshness=_clean_text(arguments.get("freshness")),
        site=_clean_text(arguments.get("site")),
        domains_include=_clean_list(arguments.get("domains_include")),
        domains_exclude=_clean_list(arguments.get("domains_exclude")),
    )


def build_json_schema(max_results: int) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "results": {
                "type": "array",
                "maxItems": max_results,
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "url": {"type": "string"},
                        "snippet": {"type": "string"},
                        "source": {"type": "string"},
                        "published_at": {"type": "string"},
                    },
                    "required": ["title", "url", "snippet"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["summary", "results"],
        "additionalProperties": False,
    }


def build_prompt(request: SearchRequest) -> str:
    lines = [
        "You are a web search assistant.",
        "Use the built-in web_search tool to answer this request.",
        "Do not use terminal tools or filesystem tools.",
        "Return a JSON object matching the provided schema.",
        f"Query: {request.query}",
        f"Maximum results: {request.max_results}",
    ]
    if request.language:
        lines.append(f"Language preference: {request.language}")
    if request.freshness:
        lines.append(f"Freshness preference: {request.freshness}")
    if request.site:
        lines.append(f"Prefer results from site: {request.site}")
    if request.domains_include:
        lines.append(f"Include only these domains if possible: {', '.join(request.domains_include)}")
    if request.domains_exclude:
        lines.append(f"Exclude these domains: {', '.join(request.domains_exclude)}")
    lines.extend(
        [
            "Rules:",
            "- Keep the summary concise.",
            "- Provide up to the requested number of results.",
            "- Use empty strings for unknown optional fields.",
        ]
    )
    return "\n".join(lines)


def source_grok_home() -> Path:
    override = os.environ.get("GROK_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".grok"


@contextmanager
def temporary_grok_home(source_home: Path) -> Path:
    with tempfile.TemporaryDirectory(prefix="grok-search-mcp-") as temp_dir:
        temp_home = Path(temp_dir)
        temp_home.mkdir(parents=True, exist_ok=True)
        for filename in ("config.toml", "auth.json", "version.json"):
            src = source_home / filename
            if src.exists():
                shutil.copy2(src, temp_home / filename)
        yield temp_home


def grok_command() -> str:
    return os.environ.get("GROK_SEARCH_MCP_GROK_COMMAND") or shutil.which("grok") or "grok"


def run_grok_search(request: SearchRequest) -> SearchResponse:
    grok = grok_command()
    schema = build_json_schema(request.max_results)
    prompt = build_prompt(request)
    source_home = source_grok_home()

    with temporary_grok_home(source_home) as grok_home:
        env = os.environ.copy()
        env["GROK_HOME"] = str(grok_home)
        args = [
            grok,
            "--no-auto-update",
            "--cwd",
            "/tmp",
            "--always-approve",
            "--json-schema",
            json.dumps(schema, ensure_ascii=False),
            "-p",
            prompt,
            "--output-format",
            "json",
            "--no-alt-screen",
        ]
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                env=env,
                timeout=300,
                cwd="/tmp",
            )
        except subprocess.TimeoutExpired as exc:
            raise GrokSearchError("Grok search timed out.") from exc

    if proc.returncode != 0:
        raise GrokSearchError((proc.stderr or proc.stdout or "grok failed").strip())

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GrokSearchError(f"Unexpected Grok output: {proc.stdout[:500]}") from exc

    parsed = parse_grok_payload(payload)
    return parsed


def parse_grok_payload(payload: dict[str, Any]) -> SearchResponse:
    structured = payload.get("structuredOutput")
    if not isinstance(structured, dict):
        text = payload.get("text", "")
        try:
            structured = json.loads(text)
        except Exception as exc:
            raise GrokSearchError("Grok did not return structured search results.") from exc

    summary = str(structured.get("summary", "")).strip()
    raw_results = structured.get("results", [])
    results: list[SearchResult] = []
    if isinstance(raw_results, list):
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            results.append(
                SearchResult(
                    title=str(item.get("title", "")).strip(),
                    url=str(item.get("url", "")).strip(),
                    snippet=str(item.get("snippet", "")).strip(),
                    source=str(item.get("source", "")).strip(),
                    published_at=str(item.get("published_at", "")).strip(),
                )
            )

    if not summary:
        summary = str(payload.get("text", "")).strip()

    return SearchResponse(summary=summary, results=tuple(results), raw=payload)


def response_to_dict(response: SearchResponse) -> dict[str, Any]:
    return {
        "summary": response.summary,
        "results": [
            {
                "title": item.title,
                "url": item.url,
                "snippet": item.snippet,
                "source": item.source,
                "published_at": item.published_at,
            }
            for item in response.results
        ],
    }
