import unittest

from app.ui.markdown_render import markdown_to_html


class TestMarkdownRenderer(unittest.TestCase):
    def test_renders_table_and_escapes_redacted_angle_brackets(self) -> None:
        md = (
            "Found **2 networks**:\n\n"
            "| SSID | Status | Channel |\n"
            "| --- | --- | --- |\n"
            "| <redacted> | Current | 10 |\n"
            "| OfficeWiFi | Nearby | 36 |\n"
        )
        rendered = markdown_to_html(md)
        self.assertIn("<table", rendered)
        self.assertIn("<th", rendered)
        self.assertIn("&lt;redacted&gt;", rendered)
        self.assertIn("OfficeWiFi", rendered)
        self.assertIn("<b style='color:#ffffff;'>2 networks</b>", rendered)

    def test_renders_lists_and_code_blocks(self) -> None:
        md = (
            "### Steps\n"
            "1. First step\n"
            "2. Second step\n\n"
            "- Bullet `one`\n"
            "- Bullet two\n\n"
            "```bash\n"
            "ping 8.8.8.8\n"
            "```\n"
        )
        rendered = markdown_to_html(md)
        self.assertIn("<ol", rendered)
        self.assertIn("<ul", rendered)
        self.assertIn("<code", rendered)
        self.assertIn("<pre", rendered)
        self.assertIn("ping 8.8.8.8", rendered)


if __name__ == "__main__":
    unittest.main()
