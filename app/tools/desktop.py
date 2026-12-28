import re
import subprocess
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.tools.filesystem import _resolve_safe_path
from app.tools.registry import ToolRegistry, ToolSpec

_SAFE_APP_NAME_RE = re.compile(r"^[A-Za-z0-9 ._+-]{1,80}$")
_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
_SAFE_SHORTCUT_KEY_RE = re.compile(r"^[A-Za-z0-9]$")
_LSAPPINFO_NAME_RE = re.compile(r'-"([^"]+)"')
_SUPPORTED_BROWSERS = {
    "safari": "Safari",
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "brave": "Brave Browser",
    "brave browser": "Brave Browser",
    "arc": "Arc",
    "edge": "Microsoft Edge",
    "microsoft edge": "Microsoft Edge",
    "firefox": "Firefox",
}
_CHROMIUM_BROWSERS = {"Google Chrome", "Brave Browser", "Arc", "Microsoft Edge"}
_MODIFIER_MAP = {
    "command": "command down",
    "cmd": "command down",
    "shift": "shift down",
    "option": "option down",
    "alt": "option down",
    "control": "control down",
    "ctrl": "control down",
}
MAX_CLIPBOARD_CHARS = 10_000

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


def _default_runner(
    cmd: list[str],
    *,
    input_text: str | None = None,
    timeout: int = 10,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _validate_app_name(app_name: str) -> str:
    cleaned = app_name.strip()
    if not _SAFE_APP_NAME_RE.match(cleaned):
        raise ValueError(
            f"Invalid application name '{app_name}': only letters, digits, spaces, '.', '_', '+', '-' are allowed."
        )
    return cleaned


class EmptyDesktopArgs(BaseModel):
    pass


class TakeScreenshotArgs(BaseModel):
    filename: str = Field(
        default="",
        description="Optional relative PNG path inside workspace (e.g. 'screenshots/screen.png'). Defaults to a timestamped file.",
    )


class OpenApplicationArgs(BaseModel):
    app_name: str = Field(
        ...,
        min_length=1,
        max_length=80,
        description="Name of the macOS application to open or focus (e.g. 'Notes', 'Safari', 'Calculator').",
    )


class OpenBrowserTabArgs(BaseModel):
    browser: str = Field(
        default="Safari",
        description="Browser to use: Safari, Google Chrome, Arc, Brave Browser, Microsoft Edge, or Firefox.",
    )
    url: str = Field(
        default="",
        max_length=2048,
        description="Optional http:// or https:// URL to open in the new tab. Leave empty for a blank tab.",
    )


class OpenUrlArgs(BaseModel):
    url: str = Field(
        ...,
        min_length=8,
        max_length=2048,
        description="Public http:// or https:// URL to open in the default macOS browser.",
    )


class PressShortcutArgs(BaseModel):
    key: str = Field(
        ...,
        min_length=1,
        max_length=1,
        description="Single letter or digit key to press (e.g. 't', 'l', 'n', 'r').",
    )
    modifiers: list[str] = Field(
        default_factory=lambda: ["command"],
        description="Modifier keys: command, shift, option, control.",
    )
    app_name: str = Field(
        default="",
        max_length=80,
        description="Optional macOS app to focus first before sending the shortcut.",
    )


class SendNotificationArgs(BaseModel):
    title: str = Field(..., min_length=1, max_length=120, description="Notification title")
    message: str = Field(..., min_length=1, max_length=500, description="Notification body text")


class PingHostArgs(BaseModel):
    host: str = Field(
        default="8.8.8.8",
        min_length=1,
        max_length=253,
        description="Hostname or IPv4 address to ping (e.g. '8.8.8.8' or 'google.com').",
    )
    count: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Number of ping packets to send (1 to 5).",
    )


class SetClipboardArgs(BaseModel):
    text: str = Field(
        ...,
        min_length=1,
        max_length=MAX_CLIPBOARD_CHARS,
        description="Plain text to copy to the macOS clipboard",
    )


def register_desktop_tools(
    registry: ToolRegistry,
    allowed_root: Path,
    *,
    runner: CommandRunner = _default_runner,
) -> None:
    """Register macOS desktop inspection and approval-gated interaction tools.

    No arbitrary shell execution is exposed; every command uses fixed argv lists.
    """
    root = allowed_root.resolve()
    root.mkdir(parents=True, exist_ok=True)

    def get_active_app() -> str:
        script = (
            'tell application "System Events" to get name of first '
            "application process whose frontmost is true"
        )
        proc = runner(["osascript", "-e", script], timeout=10)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "Failed to query active macOS app.")
        return proc.stdout.strip()

    def list_running_apps() -> list[str]:
        # Use lsappinfo (instant, no macOS System Events Automation prompt hang)
        proc = runner(["lsappinfo", "visibleProcessList"], timeout=10)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "Failed to list running macOS apps.")
        raw = proc.stdout.strip()
        if not raw:
            return []
        matches = _LSAPPINFO_NAME_RE.findall(raw)
        if matches:
            return [name.replace("_", " ") for name in matches]
        return [item.strip() for item in raw.split(",") if item.strip()]

    def ping_host(host: str = "8.8.8.8", count: int = 3) -> str:
        clean_host = host.strip()
        if not _SAFE_HOST_RE.match(clean_host) or clean_host.startswith("-"):
            raise ValueError(f"Invalid hostname or IP address: '{host}'.")
        proc = runner(["ping", "-c", str(count), "-W", "2000", clean_host], timeout=15)
        output = (proc.stdout or proc.stderr).strip()
        if proc.returncode != 0:
            raise RuntimeError(output or f"Ping to '{clean_host}' failed.")
        return output

    def get_network_info() -> str:
        proc = runner(["scutil", "--nwi"], timeout=10)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "Failed to query network info.")
        return proc.stdout.strip()

    def scan_wifi_networks() -> dict[str, Any]:
        proc = runner(["system_profiler", "SPAirPortDataType"], timeout=20)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "Failed to scan Wi-Fi networks.")

        raw = proc.stdout
        lines = raw.splitlines()
        networks: list[dict[str, str]] = []
        section = ""
        current_entry: dict[str, str] | None = None

        for line in lines:
            stripped = line.strip()
            if stripped == "Current Network Information:":
                section = "current"
                current_entry = None
                continue
            if stripped == "Other Local Wi-Fi Networks:":
                section = "nearby"
                current_entry = None
                continue
            if not section or not stripped:
                continue

            indent = len(line) - len(line.lstrip(" "))
            if indent <= 10 and stripped.endswith(":"):
                section = ""
                current_entry = None
                continue
            if indent == 12 and stripped.endswith(":"):
                current_entry = {
                    "ssid": stripped[:-1],
                    "status": section,
                }
                networks.append(current_entry)
            elif current_entry is not None and ":" in stripped:
                k, v = stripped.split(":", 1)
                if k in {"Channel", "Security", "PHY Mode", "Signal / Noise"}:
                    current_entry[k.lower().replace(" / ", "_").replace(" ", "_")] = v.strip()

        redacted = any(n.get("ssid") == "<redacted>" for n in networks)
        return {
            "count": len(networks),
            "networks": networks,
            "ssids_redacted_by_macos": redacted,
            "note": (
                "macOS redacted Wi-Fi SSIDs because Location Services permission is not granted "
                "for this app (System Settings -> Privacy & Security -> Location Services). "
                "Only your connected interface has an IP address (use get_network_info)."
                if redacted
                else "Use get_network_info to see the local IP address of your connected interface."
            ),
        }

    def take_screenshot(filename: str = "") -> dict[str, Any]:
        rel_name = filename.strip()
        if not rel_name:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            rel_name = f"screenshots/screenshot_{stamp}.png"
        if not rel_name.lower().endswith(".png"):
            rel_name = f"{rel_name}.png"

        target = _resolve_safe_path(rel_name, root)
        target.parent.mkdir(parents=True, exist_ok=True)

        proc = runner(["screencapture", "-x", str(target)], timeout=15)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "screencapture failed.")

        return {
            "saved_path": str(target.relative_to(root)),
            "exists": target.exists(),
        }

    def open_application(app_name: str) -> str:
        safe_name = _validate_app_name(app_name)
        proc = runner(["open", "-a", safe_name], timeout=10)
        if proc.returncode != 0:
            raise RuntimeError(
                proc.stderr.strip() or f"Could not open application '{safe_name}'."
            )
        return f"Opened application '{safe_name}'."

    def _validate_http_url(url: str) -> str:
        cleaned = url.strip()
        if not cleaned:
            return ""
        if not (cleaned.startswith("https://") or cleaned.startswith("http://")):
            raise ValueError(
                f"Blocked URL '{url}': only http:// and https:// URLs are allowed."
            )
        return cleaned

    def open_browser_tab(browser: str = "Safari", url: str = "") -> str:
        canonical = _SUPPORTED_BROWSERS.get(browser.strip().lower())
        if canonical is None:
            supported = ", ".join(sorted(set(_SUPPORTED_BROWSERS.values())))
            raise ValueError(f"Unsupported browser '{browser}'. Choose one of: {supported}.")
        clean_url = _validate_http_url(url)

        if canonical == "Safari":
            script = (
                "on run argv\n"
                "  set targetUrl to item 1 of argv\n"
                '  tell application "Safari"\n'
                "    activate\n"
                "    if (count of windows) = 0 then\n"
                "      make new document\n"
                "    else\n"
                "      tell front window to set current tab to (make new tab)\n"
                "    end if\n"
                '    if targetUrl is not "" then\n'
                "      set URL of current tab of front window to targetUrl\n"
                "    end if\n"
                "  end tell\n"
                "end run"
            )
            proc = runner(["osascript", "-e", script, clean_url], timeout=12)
        elif canonical in _CHROMIUM_BROWSERS:
            script = (
                "on run argv\n"
                "  set targetUrl to item 1 of argv\n"
                f'  tell application "{canonical}"\n'
                "    activate\n"
                "    if (count of windows) = 0 then\n"
                "      make new window\n"
                "    else\n"
                "      tell front window to make new tab\n"
                "    end if\n"
                '    if targetUrl is not "" then\n'
                "      set URL of active tab of front window to targetUrl\n"
                "    end if\n"
                "  end tell\n"
                "end run"
            )
            proc = runner(["osascript", "-e", script, clean_url], timeout=12)
        else:
            cmd = ["open", "-a", canonical]
            if clean_url:
                cmd.append(clean_url)
            proc = runner(cmd, timeout=10)

        if proc.returncode != 0:
            raise RuntimeError(
                proc.stderr.strip() or f"Failed to open a new tab in {canonical}."
            )
        if clean_url:
            return f"Opened a new tab in {canonical} at {clean_url}."
        return f"Opened {canonical} with a new tab."

    def open_url(url: str) -> str:
        clean_url = _validate_http_url(url)
        if not clean_url:
            raise ValueError("URL cannot be empty.")
        proc = runner(["open", clean_url], timeout=10)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"Failed to open URL '{clean_url}'.")
        return f"Opened {clean_url} in default browser."

    def press_shortcut(
        key: str,
        modifiers: list[str] | None = None,
        app_name: str = "",
    ) -> str:
        clean_key = key.strip().lower()
        if not _SAFE_SHORTCUT_KEY_RE.match(clean_key):
            raise ValueError(f"Invalid shortcut key '{key}': must be a single letter or digit.")

        mods = modifiers if modifiers is not None else ["command"]
        mapped_mods: list[str] = []
        for m in mods:
            mapped = _MODIFIER_MAP.get(m.strip().lower())
            if mapped is None:
                raise ValueError(
                    f"Invalid modifier '{m}': use command, shift, option, or control."
                )
            if mapped not in mapped_mods:
                mapped_mods.append(mapped)

        if app_name.strip():
            safe_app = _validate_app_name(app_name)
            runner(["open", "-a", safe_app], timeout=10)

        using_clause = f" using {{{', '.join(mapped_mods)}}}" if mapped_mods else ""
        script = (
            "on run argv\n"
            '  tell application "System Events"\n'
            f"    keystroke (item 1 of argv){using_clause}\n"
            "  end tell\n"
            "end run"
        )
        proc = runner(["osascript", "-e", script, clean_key], timeout=10)
        if proc.returncode != 0:
            raise RuntimeError(
                proc.stderr.strip()
                or "Failed to send shortcut (ensure Accessibility & Automation are enabled)."
            )
        combo = "+".join(mods + [clean_key.upper()])
        return f"Sent keyboard shortcut {combo}."

    def send_notification(title: str, message: str) -> str:
        # Pass title & message via argv so AppleScript cannot be injected.
        script = (
            "on run argv\n"
            "  display notification (item 2 of argv) with title (item 1 of argv)\n"
            "end run"
        )
        proc = runner(["osascript", "-e", script, title, message], timeout=10)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "Failed to send macOS notification.")
        return f"Notification sent: '{title}'."

    def set_clipboard(text: str) -> str:
        proc = runner(["pbcopy"], input_text=text, timeout=10)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "Failed to write to clipboard.")
        return f"Copied {len(text)} characters to clipboard."

    registry.register(
        ToolSpec(
            name="get_active_app",
            description="Get the name of the currently focused macOS application.",
            args_model=EmptyDesktopArgs,
            handler=get_active_app,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="list_running_apps",
            description="List currently running visible macOS applications.",
            args_model=EmptyDesktopArgs,
            handler=list_running_apps,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="take_screenshot",
            description="Capture a macOS screenshot and save it as a PNG inside the workspace.",
            args_model=TakeScreenshotArgs,
            handler=take_screenshot,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="ping_host",
            description="Ping a hostname or IPv4 address (1-5 packets) to test network connectivity.",
            args_model=PingHostArgs,
            handler=ping_host,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="get_network_info",
            description="Inspect active macOS network interfaces, IP addresses, and reachability via scutil.",
            args_model=EmptyDesktopArgs,
            handler=get_network_info,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="scan_wifi_networks",
            description="Scan current and nearby Wi-Fi networks on macOS using system_profiler (SSIDs may show <redacted> without Location Services permission).",
            args_model=EmptyDesktopArgs,
            handler=scan_wifi_networks,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="open_application",
            description="Open or bring to front a macOS application by name.",
            args_model=OpenApplicationArgs,
            handler=open_application,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="open_browser_tab",
            description="Activate Safari/Chrome/Arc/Brave/Edge/Firefox and open a new tab (optionally navigating to a URL).",
            args_model=OpenBrowserTabArgs,
            handler=open_browser_tab,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="open_url",
            description="Open an http:// or https:// URL in the default macOS browser.",
            args_model=OpenUrlArgs,
            handler=open_url,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="press_shortcut",
            description="Send a macOS keyboard shortcut (e.g. Command+T) to the active or named app (requires approval).",
            args_model=PressShortcutArgs,
            handler=press_shortcut,
            risk_level="approval_required",
        )
    )
    registry.register(
        ToolSpec(
            name="send_notification",
            description="Display a macOS desktop notification.",
            args_model=SendNotificationArgs,
            handler=send_notification,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="set_clipboard",
            description="Copy text into the macOS system clipboard.",
            args_model=SetClipboardArgs,
            handler=set_clipboard,
            risk_level="safe",
        )
    )
