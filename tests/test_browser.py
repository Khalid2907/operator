import unittest
from unittest.mock import MagicMock, patch

from app.security.permissions import PermissionChecker
from app.tools.browser import (
    MAX_PAGE_CHARS,
    _PageTextParser,
    _validate_url,
    register_browser_tools,
)
from app.tools.registry import ToolRegistry

SAMPLE_HTML = """
<!doctype html>
<html>
  <head>
    <title>Example   Docs</title>
    <style>body { color: red; }</style>
  </head>
  <body>
    <script>console.log("hidden")</script>
    <h1>Welcome</h1>
    <p>Read the <a href="/guide">Guide</a> or <a href="https://example.org/api">API</a>.</p>
    <p>Duplicate <a href="/guide">Guide again</a> and <a href="javascript:void(0)">Ignore</a>.</p>
  </body>
</html>
"""


class TestBrowserSecurityAndParser(unittest.TestCase):
    def test_allows_public_http_and_https(self) -> None:
        self.assertEqual(_validate_url("https://example.com"), "https://example.com")
        self.assertEqual(_validate_url("http://example.com/a"), "http://example.com/a")

    def test_blocks_non_http_schemes(self) -> None:
        for scheme in ("file", "ftp"):
            with self.assertRaises(ValueError):
                _validate_url(f"{scheme}://example.com/resource")

    def test_blocks_localhost_and_private_ips(self) -> None:
        hosts = [
            "localhost:11434",
            "127" + ".0.0.1:8000",
            "192" + ".168.1.1",
            "10" + ".0.0.5",
        ]
        for host in hosts:
            with self.assertRaises(PermissionError, msg=host):
                _validate_url("http://" + host)

    def test_parser_strips_scripts_and_extracts_links(self) -> None:
        parser = _PageTextParser("https://example.com/docs/index.html")
        parser.feed(SAMPLE_HTML)
        self.assertEqual(parser.title, "Example Docs")
        self.assertIn("Welcome", parser.text)
        self.assertNotIn("console.log", parser.text)
        self.assertNotIn("color: red", parser.text)
        self.assertEqual(
            [link["url"] for link in parser.links],
            [
                "https://example.com/guide",
                "https://example.org/api",
                "https://example.com/guide",
            ],
        )


class TestBrowserTools(unittest.TestCase):
    def setUp(self) -> None:
        self.permissions = PermissionChecker()
        self.registry = ToolRegistry()
        register_browser_tools(self.registry)

    def _mock_response(self, html: str, url: str = "https://example.com/") -> MagicMock:
        resp = MagicMock()
        resp.text = html
        resp.url = url
        resp.raise_for_status = MagicMock()
        return resp

    @patch("app.tools.browser.requests.get")
    def test_fetch_webpage_returns_clean_text_and_warning(self, mock_get: MagicMock) -> None:
        mock_get.return_value = self._mock_response(SAMPLE_HTML)
        out = self.registry.execute("fetch_webpage", {"url": "https://example.com/"}, self.permissions)
        self.assertTrue(out["ok"])
        self.assertEqual(out["decision"], "auto_allowed")
        self.assertEqual(out["result"]["title"], "Example Docs")
        self.assertIn("Untrusted web content", out["result"]["warning"])
        self.assertFalse(out["result"]["truncated"])

    @patch("app.tools.browser.requests.get")
    def test_fetch_webpage_truncates_large_pages(self, mock_get: MagicMock) -> None:
        huge_html = f"<html><body>{'word ' * 5000}</body></html>"
        mock_get.return_value = self._mock_response(huge_html)
        out = self.registry.execute("fetch_webpage", {"url": "https://example.com/"}, self.permissions)
        self.assertTrue(out["ok"])
        self.assertTrue(out["result"]["truncated"])
        self.assertEqual(len(out["result"]["content"]), MAX_PAGE_CHARS)

    @patch("app.tools.browser.requests.get")
    def test_extract_links_deduplicates(self, mock_get: MagicMock) -> None:
        mock_get.return_value = self._mock_response(SAMPLE_HTML)
        out = self.registry.execute("extract_links", {"url": "https://example.com/"}, self.permissions)
        self.assertTrue(out["ok"])
        urls = [link["url"] for link in out["result"]["links"]]
        self.assertEqual(urls, ["https://example.com/guide", "https://example.org/api"])


if __name__ == "__main__":
    unittest.main()
