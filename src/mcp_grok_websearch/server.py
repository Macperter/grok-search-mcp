"""MCP server exposing Grok Build CLI's web_search, open_page, and find_in_page."""

import asyncio
import json
import os
import re
import shutil
from urllib.parse import urlparse

from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "grok-websearch",
    instructions=(
        "Provides web search, page reading, and in-page search via Grok Build CLI. "
        "action='search': search the web. "
        "action='open_page': fetch a URL and return its content. "
        "action='find_in_page': search for a pattern within a page. "
        "All responses are JSON strings."
    ),
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ACTION_SEARCH = "search"
ACTION_OPEN_PAGE = "open_page"
ACTION_FIND_IN_PAGE = "find_in_page"
VALID_ACTIONS = frozenset({ACTION_SEARCH, ACTION_OPEN_PAGE, ACTION_FIND_IN_PAGE})

# Parameter sets per action (url is shared by open_page and find_in_page)
_SEARCH_ONLY_PARAMS = frozenset({"query", "max_results"})
_OPEN_PAGE_ONLY_PARAMS = frozenset({"max_chars"})        # url is also used by find_in_page
_FIND_ONLY_PARAMS = frozenset({"pattern", "match_type", "case_sensitive", "context_lines", "max_matches"})
_URL_PARAM = frozenset({"url"})  # applicable to open_page and find_in_page, not search

# Params that are NOT applicable to each action (non-default values are errors)
_INAPPLICABLE: dict[str, frozenset] = {
    ACTION_SEARCH: _URL_PARAM | _OPEN_PAGE_ONLY_PARAMS | _FIND_ONLY_PARAMS,
    ACTION_OPEN_PAGE: _SEARCH_ONLY_PARAMS | _FIND_ONLY_PARAMS,
    ACTION_FIND_IN_PAGE: _SEARCH_ONLY_PARAMS | _OPEN_PAGE_ONLY_PARAMS,
}

# Default values used for inapplicable-param detection
_DEFAULTS = {
    "query": None,
    "max_results": 5,
    "url": None,
    "max_chars": 20_000,
    "pattern": None,
    "match_type": "literal",
    "case_sensitive": False,
    "context_lines": 50,
    "max_matches": 50,
}


# ---------------------------------------------------------------------------
# Grok CLI helpers
# ---------------------------------------------------------------------------


def _find_grok() -> str:
    """Locate the grok binary, checking PATH and common install locations."""
    found = shutil.which("grok")
    if found:
        return found

    candidates = [
        os.path.expanduser("~/mybin/grok"),
        os.path.expanduser("~/.local/bin/grok"),
        os.path.expanduser("~/bin/grok"),
        "/usr/local/bin/grok",
        "/usr/bin/grok",
    ]
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path

    raise FileNotFoundError(
        "grok CLI not found. "
        "Install it from https://x.ai/cli and authenticate with `grok login`, "
        "or set GROK_CODE_XAI_API_KEY in the environment."
    )


def _build_env() -> dict[str, str]:
    """Build subprocess environment, injecting API key when available."""
    env = os.environ.copy()
    api_key = os.environ.get("GROK_CODE_XAI_API_KEY") or os.environ.get("XAI_API_KEY")
    if api_key:
        env["GROK_CODE_XAI_API_KEY"] = api_key
    return env


async def _run_grok(prompt: str, grok_bin: str, max_turns: int = 10) -> str:
    """Run grok CLI with the given prompt; return decoded stdout.

    Raises ValueError on auth failure, timeout, or non-zero exit.
    Raises FileNotFoundError (wrapped as ValueError) if binary is missing.
    """
    cmd = [
        grok_bin,
        "--no-auto-update",
        # Workaround: run_terminal_cmd triggers auto_background_on_timeout bug
        # in grok <= 0.2.93 headless mode.
        "--disallowed-tools", "run_terminal_cmd",
        "--output-format", "plain",
        "--max-turns", str(max_turns),
        "-p", prompt,
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_build_env(),
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=90.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise ValueError(
                "grok timed out after 90 seconds. "
                "Check your network connection and grok authentication."
            )
    except FileNotFoundError as exc:
        raise ValueError(str(exc)) from exc

    if proc.returncode != 0:
        err = stderr.decode(errors="replace").strip()
        if "sign in" in err.lower() or "login" in err.lower() or "auth" in err.lower():
            raise ValueError(
                f"grok authentication required. Run `grok login` or set "
                f"GROK_CODE_XAI_API_KEY. Detail: {err}"
            )
        raise ValueError(
            f"grok exited with code {proc.returncode}: {err or '(no output)'}"
        )

    return stdout.decode(errors="replace").strip()


# ---------------------------------------------------------------------------
# JSON extraction
# ---------------------------------------------------------------------------


def _extract_json(text: str) -> dict:
    """Extract the first top-level JSON object from text.

    Strips markdown code fences and any conversational preamble before the
    opening brace.  Raises ValueError when no valid JSON object is found.
    """
    # Remove markdown code fences (```json ... ``` or ``` ... ```)
    text = re.sub(r"```(?:json)?\s*\n?", "", text)
    text = re.sub(r"\n?```", "", text)
    text = text.strip()

    brace_start = text.find("{")
    if brace_start < 0:
        raise ValueError(f"No JSON object found in grok output: {text[:300]!r}")

    depth = 0
    brace_end = -1
    in_string = False
    escape = False
    for i, ch in enumerate(text[brace_start:], brace_start):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                brace_end = i
                break

    if brace_end < 0:
        raise ValueError(f"Unbalanced braces in grok JSON output: {text[:300]!r}")

    try:
        return json.loads(text[brace_start : brace_end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON from grok: {exc}") from exc


# ---------------------------------------------------------------------------
# Parameter validation helpers
# ---------------------------------------------------------------------------


def _validate_url(url: str) -> None:
    """Raise ValueError if url is not an absolute http/https URL."""
    try:
        parsed = urlparse(url)
    except Exception as exc:
        raise ValueError(f"Malformed URL {url!r}: {exc}") from exc

    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"URL must be absolute (include scheme and host): {url!r}")

    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            f"URL scheme must be 'http' or 'https', got {parsed.scheme!r}: {url!r}"
        )


def _domain_from_url(url: str) -> str | None:
    """Return the netloc of a URL, or None on failure."""
    try:
        return urlparse(url).netloc or None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Action implementations
# ---------------------------------------------------------------------------


async def _do_search(query: str, max_results: int, grok_bin: str) -> str:
    """Execute web search and return a JSON string."""
    prompt = (
        f"Use web_search to search for: {query!r}. "
        f"Return at most {max_results} result(s). "
        "Output ONLY a single valid JSON object — no preamble, no markdown fences, no trailing text. "
        "Exact schema:\n"
        '{\n'
        '  "results": [\n'
        '    {\n'
        '      "title": "string or null",\n'
        '      "url": "string",\n'
        '      "domain": "string or null",\n'
        '      "summary": "string or null",\n'
        '      "snippet": "string or null (max 1000 chars)",\n'
        '      "published_at": "ISO-8601 string or null",\n'
        '      "last_crawled_at": "ISO-8601 string or null",\n'
        '      "citation_id": "web:N"\n'
        '    }\n'
        '  ],\n'
        '  "total_results": integer\n'
        '}\n'
        "Rules: set missing fields to null; snippet <= 1000 chars; "
        "citation_id uses [web:N] from search results or generate web:0, web:1 etc.; "
        "output ONLY the JSON object."
    )

    raw = await _run_grok(prompt, grok_bin)

    try:
        data = _extract_json(raw)
    except ValueError as exc:
        raise ValueError(f"grok returned unparseable output for search: {exc}") from exc

    raw_results = data.get("results") or []
    if not isinstance(raw_results, list):
        raw_results = []

    total_upstream = data.get("total_results")
    if not isinstance(total_upstream, int) or total_upstream < 0:
        total_upstream = len(raw_results)

    # Build validated result list, drop entries with missing/invalid URL
    results: list[dict] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        item_url = item.get("url")
        if not item_url or not isinstance(item_url, str):
            continue
        try:
            parsed = urlparse(item_url)
            if not parsed.scheme or not parsed.netloc:
                continue
        except Exception:
            continue

        snippet: str | None = item.get("snippet") or None
        snippet_truncated = False
        if snippet and len(snippet) > 1000:
            snippet = snippet[:1000]
            snippet_truncated = True

        domain = item.get("domain") or _domain_from_url(item_url)
        idx = len(results)
        results.append({
            "rank": idx + 1,
            "title": item.get("title") or None,
            "url": item_url,
            "domain": domain,
            "summary": item.get("summary") or None,
            "snippet": snippet,
            "snippet_truncated": snippet_truncated,
            "published_at": item.get("published_at") or None,
            "last_crawled_at": item.get("last_crawled_at") or None,
            "citation_id": item.get("citation_id") or f"web:{idx}",
        })

        if len(results) >= max_results:
            break

    truncated = len(raw_results) > max_results or total_upstream > max_results

    if not results:
        return json.dumps(
            {
                "action": ACTION_SEARCH,
                "status": "no_results",
                "query": query,
                "results": [],
                "total_results": 0,
                "truncated": False,
                "message": "No results found.",
            },
            ensure_ascii=False,
        )

    return json.dumps(
        {
            "action": ACTION_SEARCH,
            "status": "completed",
            "query": query,
            "results": results,
            "total_results": total_upstream,
            "truncated": truncated,
        },
        ensure_ascii=False,
    )


async def _fetch_page_content(url: str, grok_bin: str) -> tuple[str | None, str]:
    """Fetch a page via Grok and return (title, content).

    Returns the raw Markdown content without any length cap so callers can
    apply their own limits (open_page caps to max_chars; find_in_page needs
    the full text for matching).
    """
    prompt = (
        f"Use open_page (or your web-browsing capability) to fetch this URL: {url}\n"
        "Output ONLY a single valid JSON object — no preamble, no markdown fences, "
        "no trailing text. Exact schema:\n"
        '{\n'
        '  "title": "page title string or null",\n'
        '  "content": "full cleaned page body in Markdown"\n'
        '}\n'
        "- content must be the complete body text, not just a snippet.\n"
        "- Output ONLY the JSON object."
    )

    raw = await _run_grok(prompt, grok_bin, max_turns=10)

    try:
        data = _extract_json(raw)
    except ValueError as exc:
        raise ValueError(f"grok returned unparseable output for page fetch: {exc}") from exc

    title: str | None = data.get("title") or None
    content = data.get("content") or ""
    if not isinstance(content, str):
        content = str(content)

    return title, content


async def _do_open_page(url: str, max_chars: int, grok_bin: str) -> str:
    """Open a URL and return its content as a JSON string."""
    title, content = await _fetch_page_content(url, grok_bin)

    original_chars = len(content)
    compressed = False
    if original_chars > max_chars:
        content = content[:max_chars]
        compressed = True

    return json.dumps(
        {
            "action": ACTION_OPEN_PAGE,
            "status": "completed",
            "url": url,
            "title": title,
            "content": content,
            "compressed": compressed,
            "original_chars": original_chars,
            "returned_chars": len(content),
        },
        ensure_ascii=False,
    )


def _build_line_matcher(
    pattern: str, match_type: str, case_sensitive: bool
):
    """Return (line_matches_fn, count_fn) for the given pattern/type/case."""
    if match_type == "regex":
        flags = 0 if case_sensitive else re.IGNORECASE
        compiled = re.compile(pattern, flags)

        def line_matches(line: str) -> bool:
            return bool(compiled.search(line))

        def count_fn(line: str) -> int:
            return len(list(compiled.finditer(line)))

    else:  # literal
        if case_sensitive:
            def line_matches(line: str) -> bool:  # type: ignore[misc]
                return pattern in line

            def count_fn(line: str) -> int:  # type: ignore[misc]
                count = 0
                start = 0
                pat_len = len(pattern)
                while True:
                    idx = line.find(pattern, start)
                    if idx < 0:
                        break
                    count += 1
                    start = idx + pat_len
                return count
        else:
            pat_lower = pattern.lower()

            def line_matches(line: str) -> bool:  # type: ignore[misc]
                return pat_lower in line.lower()

            def count_fn(line: str) -> int:  # type: ignore[misc]
                count = 0
                start = 0
                line_lower = line.lower()
                pat_len = len(pat_lower)
                while True:
                    idx = line_lower.find(pat_lower, start)
                    if idx < 0:
                        break
                    count += 1
                    start = idx + pat_len
                return count

    return line_matches, count_fn


async def _do_find_in_page(
    url: str,
    pattern: str,
    match_type: str,
    case_sensitive: bool,
    context_lines: int,
    max_matches: int,
    grok_bin: str,
) -> str:
    """Search for pattern in a page's content; return JSON string."""
    _title, content = await _fetch_page_content(url, grok_bin)

    lines = content.splitlines()
    line_matches, count_fn = _build_line_matcher(pattern, match_type, case_sensitive)

    # Collect every matching line index
    all_match_indices = [i for i, line in enumerate(lines) if line_matches(line)]
    total_matches = len(all_match_indices)
    truncated = total_matches > max_matches
    selected_indices = all_match_indices[:max_matches]

    no_match_base = {
        "action": ACTION_FIND_IN_PAGE,
        "url": url,
        "pattern": pattern,
        "match_type": match_type,
        "case_sensitive": case_sensitive,
        "context_lines": context_lines,
    }

    if not selected_indices:
        return json.dumps(
            {
                **no_match_base,
                "status": "no_matches",
                "matches": [],
                "total_matches": 0,
                "returned_matches": 0,
                "truncated": False,
                "message": "No matches found.",
            },
            ensure_ascii=False,
        )

    n = len(lines)
    matches = []
    for line_num in selected_indices:
        # context_before: lines strictly before the match line
        before_start = max(0, line_num - context_lines)
        context_before = [
            {"line_number": j, "text": lines[j]}
            for j in range(before_start, line_num)
        ]

        # context_after: lines strictly after the match line
        after_end = min(n, line_num + context_lines + 1)
        context_after = [
            {"line_number": j, "text": lines[j]}
            for j in range(line_num + 1, after_end)
        ]

        matches.append(
            {
                "line_number": line_num,
                "text": lines[line_num],
                "match_count": count_fn(lines[line_num]),
                "context_before": context_before,
                "context_after": context_after,
            }
        )

    return json.dumps(
        {
            "action": ACTION_FIND_IN_PAGE,
            "status": "completed",
            "url": url,
            "pattern": pattern,
            "match_type": match_type,
            "case_sensitive": case_sensitive,
            "context_lines": context_lines,
            "matches": matches,
            "total_matches": total_matches,
            "returned_matches": len(matches),
            "truncated": truncated,
        },
        ensure_ascii=False,
    )


# ---------------------------------------------------------------------------
# MCP tool
# ---------------------------------------------------------------------------


@mcp.tool()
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
    """Search the web, open a page, or find content within a page.

    action='search'       — search the web and return structured results (JSON).
    action='open_page'    — fetch a URL and return its title and Markdown body (JSON).
    action='find_in_page' — fetch a URL and search for a pattern line-by-line (JSON).

    Args:
        action: One of 'search', 'open_page', 'find_in_page'. Default: 'search'.
        query: [search] Search query string. Required for search.
        max_results: [search] Results to return. Range 1-30. Default: 5.
        url: [open_page, find_in_page] Absolute http/https URL. Required.
        max_chars: [open_page] Max content characters to return. Range 1-100000. Default: 20000.
        pattern: [find_in_page] Search pattern. Required for find_in_page.
        match_type: [find_in_page] 'literal' or 'regex'. Default: 'literal'.
        case_sensitive: [find_in_page] Case-sensitive matching. Default: False.
        context_lines: [find_in_page] Context lines around each match. Range 0-10000. Default: 50.
        max_matches: [find_in_page] Max matching lines to return. Range 1-1000. Default: 50.

    Returns:
        A JSON string with 'action', 'status', and action-specific fields.
        Parameter errors and execution failures are raised as MCP tool errors.
    """
    # ---- action validation ----
    if action not in VALID_ACTIONS:
        raise ValueError(
            f"Unknown action {action!r}. Must be one of: "
            + ", ".join(sorted(VALID_ACTIONS))
        )

    # ---- inapplicable parameter detection ----
    # Detect non-default values supplied for params that don't apply to this action.
    _current_values: dict[str, object] = {
        "query": query,
        "max_results": max_results,
        "url": url,
        "max_chars": max_chars,
        "pattern": pattern,
        "match_type": match_type,
        "case_sensitive": case_sensitive,
        "context_lines": context_lines,
        "max_matches": max_matches,
    }
    for param in _INAPPLICABLE[action]:
        if _current_values[param] != _DEFAULTS[param]:
            raise ValueError(
                f"Parameter {param!r} is not applicable to action={action!r}."
            )

    # ---- locate grok binary ----
    try:
        grok_bin = _find_grok()
    except FileNotFoundError as exc:
        raise ValueError(str(exc)) from exc

    # ---- dispatch ----
    if action == ACTION_SEARCH:
        if query is None or not query.strip():
            raise ValueError(
                "'query' is required and must not be empty for action='search'."
            )
        max_results = max(1, min(max_results, 30))
        return await _do_search(query.strip(), max_results, grok_bin)

    if action == ACTION_OPEN_PAGE:
        if url is None:
            raise ValueError("'url' is required for action='open_page'.")
        _validate_url(url)
        max_chars = max(1, min(max_chars, 100_000))
        return await _do_open_page(url, max_chars, grok_bin)

    # action == ACTION_FIND_IN_PAGE
    if url is None:
        raise ValueError("'url' is required for action='find_in_page'.")
    if pattern is None or not pattern.strip():
        raise ValueError(
            "'pattern' is required and must not be empty for action='find_in_page'."
        )
    if match_type not in ("literal", "regex"):
        raise ValueError(
            f"'match_type' must be 'literal' or 'regex', got {match_type!r}."
        )
    _validate_url(url)
    context_lines = max(0, min(context_lines, 10_000))
    max_matches = max(1, min(max_matches, 1_000))

    # Validate regex before making any network call
    if match_type == "regex":
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            re.compile(pattern, flags)
        except re.error as exc:
            raise ValueError(f"Invalid regex pattern {pattern!r}: {exc}") from exc

    return await _do_find_in_page(
        url,
        pattern.strip(),
        match_type,
        case_sensitive,
        context_lines,
        max_matches,
        grok_bin,
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    """Entry point for uvx / direct execution."""
    mcp.run()


if __name__ == "__main__":
    main()
