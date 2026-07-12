from __future__ import annotations

import json
import tempfile
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from grok_search_mcp.core import (
    SearchRequest,
    build_json_schema,
    build_prompt,
    normalize_search_request,
    parse_grok_payload,
    temporary_grok_home,
)


class CoreTests(unittest.TestCase):
    def test_normalize_request(self) -> None:
        req = normalize_search_request(
            {
                "query": "xAI",
                "max_results": "7",
                "language": "zh-CN",
                "freshness": "week",
                "site": "",
                "domains_include": ["x.ai", ""],
                "domains_exclude": [],
            }
        )
        self.assertEqual(req.max_results, 7)
        self.assertEqual(req.domains_include, ("x.ai",))

    def test_prompt_mentions_filters(self) -> None:
        prompt = build_prompt(
            SearchRequest(
                query="xAI",
                max_results=3,
                language="zh-CN",
                freshness="week",
                site="x.ai",
                domains_include=("x.ai",),
                domains_exclude=("wikipedia.org",),
            )
        )
        self.assertIn("xAI", prompt)
        self.assertIn("Language preference: zh-CN", prompt)
        self.assertIn("Exclude these domains", prompt)

    def test_parse_payload(self) -> None:
        payload = {
            "text": "{\"summary\":\"hello\",\"results\":[{\"title\":\"a\",\"url\":\"u\",\"snippet\":\"s\"}]}",
            "structuredOutput": {
                "summary": "hello",
                "results": [{"title": "a", "url": "u", "snippet": "s"}],
            },
        }
        response = parse_grok_payload(payload)
        self.assertEqual(response.summary, "hello")
        self.assertEqual(response.results[0].title, "a")

    def test_copy_grok_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "config.toml").write_text("abc", encoding="utf-8")
            (src / "auth.json").write_text("def", encoding="utf-8")
            from grok_search_mcp.core import temporary_grok_home

            with temporary_grok_home(src) as dst:
                self.assertEqual((dst / "config.toml").read_text(encoding="utf-8"), "abc")
                self.assertEqual((dst / "auth.json").read_text(encoding="utf-8"), "def")


if __name__ == "__main__":
    unittest.main()
