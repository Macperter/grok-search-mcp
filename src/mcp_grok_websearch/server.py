"""MCP server that wraps Grok Build CLI's built-in web_search tool."""

import asyncio
import os
import shutil

from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "grok-websearch",
    instructions=(
        "This server provides web search capability powered by Grok Build CLI. "
        "Use the web_search tool to retrieve up-to-date information from the internet."
    ),
)


def _find_grok() -> str:
    """Locate the grok binary, checking PATH and common install locations."""
    # Prefer PATH lookup first
    found = shutil.which("grok")
    if found:
        return found

    # Common locations used by the xAI installer and manual setups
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
    """Build the subprocess environment, injecting API key when available."""
    env = os.environ.copy()

    # Support both common key names; GROK_CODE_XAI_API_KEY is the canonical one
    api_key = os.environ.get("GROK_CODE_XAI_API_KEY") or os.environ.get("XAI_API_KEY")
    if api_key:
        env["GROK_CODE_XAI_API_KEY"] = api_key

    return env


@mcp.tool()
async def web_search(query: str, max_results: int = 5) -> str:
    """Search the web using Grok's built-in web search capability.

    Performs a real-time web search via the Grok Build CLI and returns
    structured results including title, URL, and a brief summary for each hit.

    Args:
        query: The search query string.
        max_results: Number of results to return. Must be between 1 and 20 (default: 5).

    Returns:
        Formatted search results, one per section separated by '---'.
    """
    max_results = max(1, min(max_results, 20))
    grok_bin = _find_grok()

    prompt = (
        f"Use web_search to search for: {query!r}. "
        f"Return exactly {max_results} result(s). "
        "Format EACH result strictly as:\n"
        "Title: <title>\n"
        "URL: <url>\n"
        "Summary: <one or two sentence description>\n"
        "---\n"
        "Output only the results, no preamble or closing remarks."
    )

    cmd = [
        grok_bin,
        "--no-auto-update",
        # Disable run_terminal_cmd to avoid an upstream bug with
        # auto_background_on_timeout in headless mode (grok ≤ 0.2.93)
        "--disallowed-tools", "run_terminal_cmd",
        "--output-format", "plain",
        "--max-turns", "5",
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
            raise RuntimeError(
                "grok web_search timed out after 90 seconds. "
                "Check your network connection and grok authentication."
            )
    except FileNotFoundError as exc:
        raise RuntimeError(str(exc)) from exc

    if proc.returncode != 0:
        err = stderr.decode(errors="replace").strip()
        # Surface authentication errors explicitly
        if "sign in" in err.lower() or "login" in err.lower() or "auth" in err.lower():
            raise RuntimeError(
                f"grok authentication required. Run `grok login` or set "
                f"GROK_CODE_XAI_API_KEY. Detail: {err}"
            )
        raise RuntimeError(
            f"grok exited with code {proc.returncode}: {err or '(no output)'}"
        )

    result = stdout.decode(errors="replace").strip()
    if not result:
        return "No results found."

    # Strip any conversational preamble that grok may add before the first result
    title_idx = result.find("Title:")
    if title_idx > 0:
        result = result[title_idx:]

    return result


def main() -> None:
    """Entry point for uvx / direct execution."""
    mcp.run()


if __name__ == "__main__":
    main()
