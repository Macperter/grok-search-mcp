"""Tests for mcp_grok_websearch.server.

All tests that would call the real grok binary mock _run_grok so the suite
runs offline.  Integration with a live grok binary is out of scope here.
"""

import json
import re
import pytest
import asyncio
from unittest.mock import AsyncMock, patch, MagicMock

# Module under test
from mcp_grok_websearch.server import (
    ACTION_FIND_IN_PAGE,
    ACTION_OPEN_PAGE,
    ACTION_SEARCH,
    _build_line_matcher,
    _do_find_in_page,
    _do_open_page,
    _do_search,
    _extract_json,
    _find_grok,
    _validate_url,
    web_search,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FAKE_GROK = "/fake/grok"


def _grok_returns(payload: dict):
    """Patch _run_grok to return a JSON string of payload."""
    return patch(
        "mcp_grok_websearch.server._run_grok",
        new_callable=AsyncMock,
        return_value=json.dumps(payload),
    )


def _grok_raises(exc: Exception):
    """Patch _run_grok to raise exc."""
    return patch(
        "mcp_grok_websearch.server._run_grok",
        new_callable=AsyncMock,
        side_effect=exc,
    )


def _find_grok_ok():
    """Patch _find_grok to return FAKE_GROK."""
    return patch("mcp_grok_websearch.server._find_grok", return_value=FAKE_GROK)


# ---------------------------------------------------------------------------
# _extract_json
# ---------------------------------------------------------------------------


class TestExtractJson:
    def test_plain_json(self):
        assert _extract_json('{"a": 1}') == {"a": 1}

    def test_strips_preamble(self):
        assert _extract_json('Here is the result:\n{"x": 2}') == {"x": 2}

    def test_strips_code_fence_json(self):
        text = "```json\n{\"k\": \"v\"}\n```"
        assert _extract_json(text) == {"k": "v"}

    def test_strips_code_fence_plain(self):
        text = "```\n{\"k\": \"v\"}\n```"
        assert _extract_json(text) == {"k": "v"}

    def test_nested_object(self):
        raw = '{"a": {"b": {"c": 3}}}'
        assert _extract_json(raw) == {"a": {"b": {"c": 3}}}

    def test_string_with_braces(self):
        raw = '{"msg": "hello {world}"}'
        result = _extract_json(raw)
        assert result == {"msg": "hello {world}"}

    def test_no_json_raises(self):
        with pytest.raises(ValueError, match="No JSON"):
            _extract_json("no braces here")

    def test_unbalanced_raises(self):
        with pytest.raises(ValueError):
            _extract_json('{"a": 1')

    def test_invalid_json_raises(self):
        with pytest.raises(ValueError):
            _extract_json("{bad json}")


# ---------------------------------------------------------------------------
# _validate_url
# ---------------------------------------------------------------------------


class TestValidateUrl:
    def test_valid_http(self):
        _validate_url("http://example.com/path")

    def test_valid_https(self):
        _validate_url("https://example.com")

    def test_relative_raises(self):
        with pytest.raises(ValueError, match="absolute"):
            _validate_url("/relative/path")

    def test_ftp_raises(self):
        with pytest.raises(ValueError, match="http"):
            _validate_url("ftp://example.com")

    def test_no_scheme_raises(self):
        with pytest.raises(ValueError):
            _validate_url("example.com")

    def test_empty_raises(self):
        with pytest.raises(ValueError):
            _validate_url("")


# ---------------------------------------------------------------------------
# _find_grok
# ---------------------------------------------------------------------------


class TestFindGrok:
    def test_found_on_path(self, tmp_path):
        fake = tmp_path / "grok"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)
        with patch("shutil.which", return_value=str(fake)):
            assert _find_grok() == str(fake)

    def test_found_in_candidates(self, tmp_path):
        fake = tmp_path / "grok"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)
        # Simulate PATH miss, but binary exists at a candidate path
        with patch("shutil.which", return_value=None), \
             patch(
                 "mcp_grok_websearch.server.os.path.expanduser",
                 return_value=str(fake),
             ), \
             patch("os.path.isfile", return_value=True), \
             patch("os.access", return_value=True):
            result = _find_grok()
        assert result == str(fake)

    def test_not_found_raises(self):
        with patch("shutil.which", return_value=None), \
             patch("os.path.isfile", return_value=False):
            with pytest.raises(FileNotFoundError, match="grok CLI not found"):
                _find_grok()


# ---------------------------------------------------------------------------
# _build_line_matcher
# ---------------------------------------------------------------------------


class TestBuildLineMatcher:
    def _matches(self, pattern, match_type, case_sensitive, lines):
        lm, _ = _build_line_matcher(pattern, match_type, case_sensitive)
        return [l for l in lines if lm(l)]

    def _counts(self, pattern, match_type, case_sensitive, line):
        _, cf = _build_line_matcher(pattern, match_type, case_sensitive)
        return cf(line)

    # literal
    def test_literal_basic(self):
        assert self._matches("foo", "literal", True, ["foobar", "baz"]) == ["foobar"]

    def test_literal_case_insensitive(self):
        assert self._matches("foo", "literal", False, ["FOO", "bar"]) == ["FOO"]

    def test_literal_case_sensitive(self):
        assert self._matches("foo", "literal", True, ["FOO", "foo"]) == ["foo"]

    def test_literal_count_nonoverlap(self):
        assert self._counts("aa", "literal", True, "aaaa") == 2

    def test_literal_count_insensitive(self):
        assert self._counts("a", "literal", False, "AaA") == 3

    # regex
    def test_regex_basic(self):
        assert self._matches(r"\d+", "regex", False, ["abc123", "xyz"]) == ["abc123"]

    def test_regex_case_insensitive(self):
        assert self._matches("hello", "regex", False, ["HELLO world"]) == ["HELLO world"]

    def test_regex_case_sensitive(self):
        assert self._matches("hello", "regex", True, ["HELLO world", "hello world"]) == [
            "hello world"
        ]

    def test_regex_count(self):
        assert self._counts(r"\d", "regex", False, "a1b2c3") == 3

    def test_regex_no_overlap(self):
        # Python finditer is non-overlapping by default
        assert self._counts(r"aa", "regex", False, "aaaa") == 2


# ---------------------------------------------------------------------------
# _do_search
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestDoSearch:
    async def test_normal_results(self):
        payload = {
            "results": [
                {
                    "title": "Example",
                    "url": "https://example.com",
                    "domain": "example.com",
                    "summary": "A summary",
                    "snippet": "A snippet",
                    "published_at": "2026-01-01T00:00:00Z",
                    "last_crawled_at": None,
                    "citation_id": "web:0",
                }
            ],
            "total_results": 1,
        }
        with _grok_returns(payload):
            result = await _do_search("test", 5, FAKE_GROK)
        data = json.loads(result)
        assert data["action"] == ACTION_SEARCH
        assert data["status"] == "completed"
        assert data["query"] == "test"
        assert len(data["results"]) == 1
        r = data["results"][0]
        assert r["rank"] == 1
        assert r["url"] == "https://example.com"
        assert r["citation_id"] == "web:0"

    async def test_no_results(self):
        payload = {"results": [], "total_results": 0}
        with _grok_returns(payload):
            result = await _do_search("nothing", 5, FAKE_GROK)
        data = json.loads(result)
        assert data["status"] == "no_results"
        assert data["results"] == []
        assert data["total_results"] == 0

    async def test_snippet_truncated_at_1000(self):
        long_snippet = "x" * 1500
        payload = {
            "results": [
                {"url": "https://example.com", "snippet": long_snippet}
            ],
            "total_results": 1,
        }
        with _grok_returns(payload):
            result = await _do_search("q", 5, FAKE_GROK)
        data = json.loads(result)
        r = data["results"][0]
        assert len(r["snippet"]) == 1000
        assert r["snippet_truncated"] is True

    async def test_snippet_not_truncated(self):
        payload = {
            "results": [{"url": "https://example.com", "snippet": "short"}],
            "total_results": 1,
        }
        with _grok_returns(payload):
            result = await _do_search("q", 5, FAKE_GROK)
        data = json.loads(result)
        assert data["results"][0]["snippet_truncated"] is False

    async def test_invalid_url_entry_dropped(self):
        payload = {
            "results": [
                {"url": "not-a-url", "title": "bad"},
                {"url": "https://ok.com", "title": "good"},
            ],
            "total_results": 2,
        }
        with _grok_returns(payload):
            result = await _do_search("q", 5, FAKE_GROK)
        data = json.loads(result)
        assert len(data["results"]) == 1
        assert data["results"][0]["url"] == "https://ok.com"

    async def test_max_results_truncation(self):
        payload = {
            "results": [
                {"url": f"https://example.com/{i}"} for i in range(10)
            ],
            "total_results": 10,
        }
        with _grok_returns(payload):
            result = await _do_search("q", 3, FAKE_GROK)
        data = json.loads(result)
        assert len(data["results"]) == 3
        assert data["truncated"] is True

    async def test_rank_increments(self):
        payload = {
            "results": [
                {"url": "https://a.com"},
                {"url": "https://b.com"},
                {"url": "https://c.com"},
            ],
            "total_results": 3,
        }
        with _grok_returns(payload):
            result = await _do_search("q", 5, FAKE_GROK)
        data = json.loads(result)
        ranks = [r["rank"] for r in data["results"]]
        assert ranks == [1, 2, 3]

    async def test_citation_id_generated_when_missing(self):
        payload = {
            "results": [
                {"url": "https://a.com"},
                {"url": "https://b.com"},
            ],
            "total_results": 2,
        }
        with _grok_returns(payload):
            result = await _do_search("q", 5, FAKE_GROK)
        data = json.loads(result)
        assert data["results"][0]["citation_id"] == "web:0"
        assert data["results"][1]["citation_id"] == "web:1"

    async def test_domain_inferred_from_url(self):
        payload = {
            "results": [{"url": "https://sub.example.com/page"}],
            "total_results": 1,
        }
        with _grok_returns(payload):
            result = await _do_search("q", 5, FAKE_GROK)
        data = json.loads(result)
        assert data["results"][0]["domain"] == "sub.example.com"

    async def test_unparseable_output_raises(self):
        with patch(
            "mcp_grok_websearch.server._run_grok",
            new_callable=AsyncMock,
            return_value="not json at all",
        ):
            with pytest.raises(ValueError, match="unparseable"):
                await _do_search("q", 5, FAKE_GROK)

    async def test_grok_run_error_propagates(self):
        with _grok_raises(ValueError("grok exited with code 1: error")):
            with pytest.raises(ValueError, match="grok exited"):
                await _do_search("q", 5, FAKE_GROK)


# ---------------------------------------------------------------------------
# _do_open_page
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestDoOpenPage:
    async def test_normal(self):
        payload = {"title": "My Page", "content": "Hello world"}
        with _grok_returns(payload):
            result = await _do_open_page("https://example.com", 20_000, FAKE_GROK)
        data = json.loads(result)
        assert data["action"] == ACTION_OPEN_PAGE
        assert data["status"] == "completed"
        assert data["title"] == "My Page"
        assert data["content"] == "Hello world"
        assert data["compressed"] is False
        assert data["original_chars"] == 11
        assert data["returned_chars"] == 11

    async def test_content_truncated_to_max_chars(self):
        long_content = "a" * 30_000
        payload = {"title": "T", "content": long_content}
        with _grok_returns(payload):
            result = await _do_open_page("https://example.com", 10_000, FAKE_GROK)
        data = json.loads(result)
        assert data["compressed"] is True
        assert data["original_chars"] == 30_000
        assert data["returned_chars"] == 10_000
        assert len(data["content"]) == 10_000

    async def test_content_not_truncated_when_under_limit(self):
        payload = {"title": None, "content": "short"}
        with _grok_returns(payload):
            result = await _do_open_page("https://example.com", 20_000, FAKE_GROK)
        data = json.loads(result)
        assert data["compressed"] is False
        assert data["title"] is None

    async def test_max_chars_boundary_exact(self):
        content = "x" * 100
        payload = {"title": "T", "content": content}
        with _grok_returns(payload):
            result = await _do_open_page("https://example.com", 100, FAKE_GROK)
        data = json.loads(result)
        assert data["compressed"] is False
        assert data["returned_chars"] == 100

    async def test_unparseable_output_raises(self):
        with patch(
            "mcp_grok_websearch.server._run_grok",
            new_callable=AsyncMock,
            return_value="garbage",
        ):
            with pytest.raises(ValueError):
                await _do_open_page("https://example.com", 20_000, FAKE_GROK)


# ---------------------------------------------------------------------------
# _do_find_in_page
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestDoFindInPage:
    _URL = "https://example.com"

    def _page(self, content: str):
        return _grok_returns({"title": "T", "content": content})

    async def test_literal_match(self):
        with self._page("line one\nfoo bar\nline three"):
            result = await _do_find_in_page(
                self._URL, "foo", "literal", False, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        assert data["status"] == "completed"
        assert data["total_matches"] == 1
        assert data["matches"][0]["line_number"] == 1
        assert data["matches"][0]["text"] == "foo bar"

    async def test_no_match(self):
        with self._page("line one\nline two"):
            result = await _do_find_in_page(
                self._URL, "xyz", "literal", False, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        assert data["status"] == "no_matches"
        assert data["matches"] == []
        assert data["total_matches"] == 0
        assert data["returned_matches"] == 0
        assert data["truncated"] is False
        assert "message" in data

    async def test_context_lines_included(self):
        content = "\n".join(["before", "match line", "after"])
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "match", "literal", False, 1, 50, FAKE_GROK
            )
        data = json.loads(result)
        m = data["matches"][0]
        assert m["context_before"] == [{"line_number": 0, "text": "before"}]
        assert m["context_after"] == [{"line_number": 2, "text": "after"}]

    async def test_context_lines_zero(self):
        content = "before\nmatch\nafter"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "match", "literal", False, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        m = data["matches"][0]
        assert m["context_before"] == []
        assert m["context_after"] == []

    async def test_line_numbers_zero_based(self):
        content = "first\nsecond\nthird"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "second", "literal", False, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        assert data["matches"][0]["line_number"] == 1

    async def test_same_line_one_record(self):
        content = "foo foo foo"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "foo", "literal", False, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        assert len(data["matches"]) == 1
        assert data["matches"][0]["match_count"] == 3

    async def test_case_sensitive(self):
        content = "FOO\nfoo"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "foo", "literal", True, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        assert data["total_matches"] == 1
        assert data["matches"][0]["text"] == "foo"

    async def test_case_insensitive(self):
        content = "FOO\nfoo"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "foo", "literal", False, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        assert data["total_matches"] == 2

    async def test_regex_match(self):
        content = "price: 123\nname: abc"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, r"\d+", "regex", False, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        assert data["total_matches"] == 1
        assert data["matches"][0]["text"] == "price: 123"

    async def test_max_matches_truncation(self):
        content = "\n".join(f"match {i}" for i in range(10))
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "match", "literal", False, 0, 3, FAKE_GROK
            )
        data = json.loads(result)
        assert data["returned_matches"] == 3
        assert data["total_matches"] == 10
        assert data["truncated"] is True

    async def test_results_sorted_by_line(self):
        content = "alpha\nbeta\ngamma\nalpha again"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "alpha", "literal", False, 0, 50, FAKE_GROK
            )
        data = json.loads(result)
        line_nums = [m["line_number"] for m in data["matches"]]
        assert line_nums == sorted(line_nums)

    async def test_context_at_start_of_file(self):
        content = "match\nline2\nline3"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "match", "literal", False, 2, 50, FAKE_GROK
            )
        data = json.loads(result)
        m = data["matches"][0]
        assert m["context_before"] == []  # no lines before line 0

    async def test_context_at_end_of_file(self):
        content = "line1\nline2\nmatch"
        with self._page(content):
            result = await _do_find_in_page(
                self._URL, "match", "literal", False, 2, 50, FAKE_GROK
            )
        data = json.loads(result)
        m = data["matches"][0]
        assert m["context_after"] == []  # no lines after last line


# ---------------------------------------------------------------------------
# web_search tool — parameter validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestWebSearchValidation:
    async def test_unknown_action_raises(self):
        with pytest.raises(ValueError, match="Unknown action"):
            await web_search(action="invalid_action")

    async def test_search_requires_query(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="query"):
                await web_search(action="search")

    async def test_search_empty_query_raises(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="query"):
                await web_search(action="search", query="   ")

    async def test_open_page_requires_url(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="url"):
                await web_search(action="open_page")

    async def test_open_page_rejects_non_https(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="http"):
                await web_search(action="open_page", url="ftp://example.com")

    async def test_find_in_page_requires_url(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="url"):
                await web_search(action="find_in_page", pattern="foo")

    async def test_find_in_page_requires_pattern(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="pattern"):
                await web_search(action="find_in_page", url="https://example.com")

    async def test_find_in_page_invalid_match_type(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="match_type"):
                await web_search(
                    action="find_in_page",
                    url="https://example.com",
                    pattern="x",
                    match_type="glob",
                )

    async def test_find_in_page_invalid_regex(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="Invalid regex"):
                await web_search(
                    action="find_in_page",
                    url="https://example.com",
                    pattern="[invalid",
                    match_type="regex",
                )

    async def test_inapplicable_param_search_with_url(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="not applicable"):
                await web_search(action="search", query="q", url="https://example.com")

    async def test_inapplicable_param_open_page_with_query(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="not applicable"):
                await web_search(
                    action="open_page", url="https://example.com", query="q"
                )

    async def test_inapplicable_param_find_in_page_with_max_results(self):
        with _find_grok_ok():
            with pytest.raises(ValueError, match="not applicable"):
                await web_search(
                    action="find_in_page",
                    url="https://example.com",
                    pattern="x",
                    max_results=10,
                )

    async def test_max_results_clamped_to_30(self):
        payload = {"results": [], "total_results": 0}
        with _find_grok_ok(), _grok_returns(payload):
            result = await web_search(action="search", query="q", max_results=999)
        data = json.loads(result)
        assert data["status"] == "no_results"

    async def test_max_results_minimum_1(self):
        payload = {
            "results": [{"url": "https://example.com"}],
            "total_results": 1,
        }
        with _find_grok_ok(), _grok_returns(payload):
            result = await web_search(action="search", query="q", max_results=-5)
        data = json.loads(result)
        assert len(data["results"]) <= 1

    async def test_grok_not_found_raises(self):
        with patch(
            "mcp_grok_websearch.server._find_grok",
            side_effect=FileNotFoundError("grok CLI not found"),
        ):
            with pytest.raises(ValueError, match="grok CLI not found"):
                await web_search(action="search", query="test")

    # backward-compat: old callers pass only query (action defaults to 'search')
    async def test_legacy_query_only_call(self):
        payload = {"results": [], "total_results": 0}
        with _find_grok_ok(), _grok_returns(payload):
            result = await web_search(query="legacy query")
        data = json.loads(result)
        assert data["action"] == ACTION_SEARCH


# ---------------------------------------------------------------------------
# web_search tool — full round-trips
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestWebSearchRoundTrip:
    async def test_search_action_returns_json(self):
        payload = {
            "results": [
                {
                    "title": "MCP Docs",
                    "url": "https://docs.mcp.io",
                    "summary": "Summary",
                    "snippet": "Snippet text",
                    "citation_id": "web:0",
                }
            ],
            "total_results": 1,
        }
        with _find_grok_ok(), _grok_returns(payload):
            result = await web_search(action="search", query="mcp", max_results=5)
        data = json.loads(result)
        assert data["action"] == ACTION_SEARCH
        assert data["status"] == "completed"

    async def test_open_page_action_returns_json(self):
        payload = {"title": "Hello", "content": "Some content"}
        with _find_grok_ok(), _grok_returns(payload):
            result = await web_search(
                action="open_page", url="https://example.com", max_chars=20_000
            )
        data = json.loads(result)
        assert data["action"] == ACTION_OPEN_PAGE
        assert data["status"] == "completed"
        assert data["url"] == "https://example.com"

    async def test_find_in_page_action_returns_json(self):
        payload = {"title": "T", "content": "hello world\ngoodbye"}
        with _find_grok_ok(), _grok_returns(payload):
            result = await web_search(
                action="find_in_page",
                url="https://example.com",
                pattern="hello",
            )
        data = json.loads(result)
        assert data["action"] == ACTION_FIND_IN_PAGE
        assert data["total_matches"] == 1

    async def test_timeout_error_propagates(self):
        with _find_grok_ok(), _grok_raises(ValueError("timed out after 90 seconds")):
            with pytest.raises(ValueError, match="timed out"):
                await web_search(action="search", query="q")

    async def test_auth_error_propagates(self):
        with _find_grok_ok(), _grok_raises(
            ValueError("grok authentication required. Run `grok login`")
        ):
            with pytest.raises(ValueError, match="authentication"):
                await web_search(action="search", query="q")
