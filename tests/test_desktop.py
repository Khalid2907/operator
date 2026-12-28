import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.security.permissions import PermissionChecker
from app.tools.desktop import register_desktop_tools
from app.tools.registry import ToolRegistry


class FakeRunner:
    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = "") -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        cmd: list[str],
        *,
        input_text: str | None = None,
        timeout: int = 10,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append({"cmd": cmd, "input_text": input_text, "timeout": timeout})
        if cmd and cmd[0] == "screencapture":
            Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\n")
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=self.returncode,
            stdout=self.stdout,
            stderr=self.stderr,
        )


class TestDesktopTools(unittest.TestCase):
    def test_get_active_app_and_list_running_apps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeRunner(stdout="Finder, Safari, Notes\n")
            registry = ToolRegistry()
            register_desktop_tools(registry, Path(tmp), runner=runner)
            perms = PermissionChecker()

            res_list = registry.execute("list_running_apps", {}, perms)
            self.assertTrue(res_list["ok"])
            self.assertEqual(res_list["result"], ["Finder", "Safari", "Notes"])
            self.assertEqual(res_list["decision"], "auto_allowed")

            runner.stdout = "Safari\n"
            res_active = registry.execute("get_active_app", {}, perms)
            self.assertTrue(res_active["ok"])
            self.assertEqual(res_active["result"], "Safari")

    def test_take_screenshot_enforces_workspace_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeRunner()
            registry = ToolRegistry()
            register_desktop_tools(registry, Path(tmp), runner=runner)
            perms = PermissionChecker()

            ok_res = registry.execute("take_screenshot", {"filename": "shot1"}, perms)
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["result"]["saved_path"], "shot1.png")
            self.assertTrue(ok_res["result"]["exists"])

            blocked = registry.execute(
                "take_screenshot", {"filename": "../../escape.png"}, perms
            )
            self.assertFalse(blocked["ok"])
            self.assertIn("Blocked path", blocked["error"])

    def test_open_application_and_browser_tab_and_injection_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeRunner()
            registry = ToolRegistry()
            register_desktop_tools(registry, Path(tmp), runner=runner)
            perms = PermissionChecker()

            # Everyday non-destructive app launch is auto-allowed
            ok = registry.execute("open_application", {"app_name": "Notes"}, perms)
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["decision"], "auto_allowed")
            self.assertEqual(runner.calls[-1]["cmd"], ["open", "-a", "Notes"])

            # Malicious shell-metacharacter app name is still rejected by Python
            bad = registry.execute(
                "open_application", {"app_name": "Notes; rm -rf /"}, perms
            )
            self.assertFalse(bad["ok"])
            self.assertIn("Invalid application name", bad["error"])

            # open_browser_tab works for Safari (blank tab + URL) and blocks file://
            tab = registry.execute("open_browser_tab", {"browser": "Safari"}, perms)
            self.assertTrue(tab["ok"])
            self.assertEqual(runner.calls[-1]["cmd"][0], "osascript")
            self.assertEqual(runner.calls[-1]["cmd"][-1], "")

            tab_url = registry.execute(
                "open_browser_tab",
                {"browser": "Chrome", "url": "https://example.com"},
                perms,
            )
            self.assertTrue(tab_url["ok"])
            self.assertEqual(runner.calls[-1]["cmd"][-1], "https://example.com")

            bad_url = registry.execute(
                "open_browser_tab",
                {"browser": "Safari", "url": "file:///etc/passwd"},
                perms,
            )
            self.assertFalse(bad_url["ok"])
            self.assertIn("Blocked URL", bad_url["error"])

    def test_press_shortcut_approval_modes_and_session_trust(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeRunner()
            registry = ToolRegistry()
            register_desktop_tools(registry, Path(tmp), runner=runner)

            # Standard mode denies when approval handler returns False
            denied_perms = PermissionChecker(approval_handler=lambda _t, _a: False)
            denied = registry.execute(
                "press_shortcut",
                {"key": "t", "modifiers": ["command"], "app_name": "Safari"},
                denied_perms,
            )
            self.assertFalse(denied["ok"])
            self.assertEqual(denied["decision"], "user_denied")

            # Session trust skips future prompts in standard mode
            denied_perms.trust_tool("press_shortcut")
            trusted = registry.execute(
                "press_shortcut",
                {"key": "t", "modifiers": ["command"]},
                denied_perms,
            )
            self.assertTrue(trusted["ok"])
            self.assertEqual(trusted["decision"], "session_trusted")

            # Auto mode allows without prompting
            auto_perms = PermissionChecker(mode="auto")
            auto_ok = registry.execute(
                "press_shortcut",
                {"key": "l", "modifiers": ["command"]},
                auto_perms,
            )
            self.assertTrue(auto_ok["ok"])
            self.assertEqual(auto_ok["decision"], "auto_allowed")

    def test_send_notification_and_clipboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeRunner()
            registry = ToolRegistry()
            register_desktop_tools(registry, Path(tmp), runner=runner)
            perms = PermissionChecker()

            notif = registry.execute(
                "send_notification",
                {"title": "OPERATOR", "message": 'Task "done"'},
                perms,
            )
            self.assertTrue(notif["ok"])
            # Ensure message is passed as argv, not interpolated into AppleScript source
            self.assertEqual(runner.calls[-1]["cmd"][-2:], ["OPERATOR", 'Task "done"'])

            clip = registry.execute(
                "set_clipboard",
                {"text": "hello clipboard"},
                perms,
            )
            self.assertTrue(clip["ok"])
            self.assertEqual(runner.calls[-1]["cmd"], ["pbcopy"])
            self.assertEqual(runner.calls[-1]["input_text"], "hello clipboard")

    def test_ping_host_and_network_info(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeRunner(stdout="3 packets transmitted, 3 packets received\n")
            registry = ToolRegistry()
            register_desktop_tools(registry, Path(tmp), runner=runner)
            perms = PermissionChecker()

            ok_ping = registry.execute("ping_host", {"host": "8.8.8.8", "count": 2}, perms)
            self.assertTrue(ok_ping["ok"])
            self.assertEqual(runner.calls[-1]["cmd"], ["ping", "-c", "2", "-W", "2000", "8.8.8.8"])

            bad_ping = registry.execute("ping_host", {"host": "8.8.8.8; ls", "count": 2}, perms)
            self.assertFalse(bad_ping["ok"])
            self.assertIn("Invalid hostname", bad_ping["error"])

            runner.stdout = "en0 : address : 192.168.1.10\n"
            net = registry.execute("get_network_info", {}, perms)
            self.assertTrue(net["ok"])
            self.assertIn("192.168.1.10", net["result"])

            runner.stdout = (
                "          Current Network Information:\n"
                "            <redacted>:\n"
                "              Channel: 10 (2GHz)\n"
                "              Security: WPA2 Personal\n"
                "          Other Local Wi-Fi Networks:\n"
                "            OfficeWiFi:\n"
                "              Channel: 36 (5GHz)\n"
                "              Security: WPA3 Personal\n"
            )
            wifi = registry.execute("scan_wifi_networks", {}, perms)
            self.assertTrue(wifi["ok"])
            self.assertEqual(wifi["result"]["count"], 2)
            self.assertTrue(wifi["result"]["ssids_redacted_by_macos"])
            self.assertEqual(wifi["result"]["networks"][1]["ssid"], "OfficeWiFi")


if __name__ == "__main__":
    unittest.main()
