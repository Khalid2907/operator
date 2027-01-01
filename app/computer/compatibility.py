"""Application compatibility registry for Rivo computer use.

Each profile captures app-specific grounding preferences, safe verification
strategies, common keyboard entry points, and known limitations. The engine uses
it to choose the cheapest reliable path (API -> AX -> browser DOM -> OCR/VLM ->
coordinates) and to avoid known unsafe assumptions (e.g. reading back password
fields in Terminal).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class AppProfile:
    key: str
    display_name: str
    aliases: tuple[str, ...]
    process_aliases: tuple[str, ...]
    category: str
    grounding_order: tuple[str, ...] = ("accessibility", "vision_ocr", "vlm", "coordinates")
    verification: tuple[str, ...] = ("ax_state", "window_title", "visual_diff")
    shortcuts: dict[str, str] = field(default_factory=dict)
    quirks: tuple[str, ...] = ()
    verified_workflows: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_PROFILES: tuple[AppProfile, ...] = (
    AppProfile(
        key="finder",
        display_name="Finder",
        aliases=("finder", "files", "访达"),
        process_aliases=("finder",),
        category="file_management",
        grounding_order=("accessibility", "vision_ocr", "vlm", "coordinates"),
        shortcuts={
            "go_to_folder": "command+shift+g",
            "new_folder": "command+shift+n",
            "search": "command+f",
            "rename": "return",
            "delete": "command+delete",
            "open_selected": "command+o",
            "list_view": "command+2",
            "column_view": "command+3",
            "back": "command+[",
            "forward": "command+]",
        },
        quirks=(
            "Sidebar and file rows expose AXOutline/AXRow elements; prefer AXPress + keyboard shortcuts.",
            "Go-to-folder accepts POSIX paths after Command+Shift+G; press Return after typing.",
        ),
        verified_workflows=("navigate folder", "create folder", "move/rename via shortcut", "search files"),
        limitations=("Icon view item labels may require OCR if AX titles are empty.",),
    ),
    AppProfile(
        key="safari",
        display_name="Safari",
        aliases=("safari",),
        process_aliases=("safari", "safari technology preview"),
        category="browser",
        grounding_order=("dom_cdp", "accessibility", "vision_ocr", "vlm", "coordinates"),
        shortcuts={
            "address_bar": "command+l",
            "new_tab": "command+t",
            "close_tab": "command+w",
            "reload": "command+r",
            "find": "command+f",
            "back": "command+[",
        },
        quirks=(
            "Rivo's isolated Playwright/CDP browser is preferred for DOM work; system Safari is handled via AX+OCR.",
            "Web content AX trees can be huge; scope queries to visible labels.",
        ),
        verified_workflows=("open URL", "read page", "search web", "fill form (isolated browser)"),
        limitations=("Safari AppleScript JS execution is disabled by default; no DOM access to the personal browser session.",),
    ),
    AppProfile(
        key="chrome",
        display_name="Google Chrome",
        aliases=("google chrome", "chrome", "chromium", "brave", "brave browser", "microsoft edge"),
        process_aliases=("google chrome", "chrome", "brave browser", "microsoft edge"),
        category="browser",
        grounding_order=("dom_cdp", "accessibility", "vision_ocr", "vlm", "coordinates"),
        shortcuts={
            "address_bar": "command+l",
            "new_tab": "command+t",
            "close_tab": "command+w",
            "reload": "command+r",
            "find": "command+f",
            "devtools": "command+option+i",
        },
        quirks=(
            "Isolated Playwright/CDP profile is used for automation; personal Chrome cookies are never read.",
            "Chromium AX trees expose buttons/links with stable titles; use semantic queries first.",
        ),
        verified_workflows=("navigate", "search", "fill forms", "upload/download in isolated profile"),
        limitations=("System Chrome profile automation intentionally unsupported to protect credentials.",),
    ),
    AppProfile(
        key="vscode",
        display_name="Visual Studio Code",
        aliases=("visual studio code", "vscode", "code"),
        process_aliases=("code", "visual studio code", "electron"),
        category="development",
        grounding_order=("accessibility", "keyboard", "vision_ocr", "vlm", "coordinates"),
        shortcuts={
            "command_palette": "command+shift+p",
            "quick_open": "command+p",
            "terminal": "control+`",
            "save": "command+s",
            "find": "command+f",
            "replace": "command+option+f",
            "go_to_line": "control+g",
            "extensions": "command+shift+x",
        },
        quirks=(
            "Electron app: AX tree is rich but sometimes deep; Command Palette/Quick Open is more reliable than clicking.",
            "Prefer editing workspace files via filesystem tools over typing into the editor.",
        ),
        verified_workflows=("open file via Quick Open", "run command via palette", "toggle terminal"),
        limitations=("Monaco editor text value readback may be limited in AX; verify via filesystem or screenshot.",),
    ),
    AppProfile(
        key="terminal",
        display_name="Terminal",
        aliases=("terminal", "iterm", "iterm2", "warp"),
        process_aliases=("terminal", "iterm", "iterm2", "warp"),
        category="system_utilities",
        grounding_order=("accessibility", "keyboard", "vision_ocr", "coordinates"),
        verification=("window_title", "ax_state", "visual_diff"),
        shortcuts={
            "new_tab": "command+t",
            "clear": "command+k",
            "interrupt": "control+c",
        },
        quirks=(
            "Never read back password prompts or echoed secrets from the terminal buffer.",
            "Shell execution is denied by default policy; Terminal typing requires explicit approval.",
        ),
        verified_workflows=("open terminal", "type approved command", "interrupt with Ctrl+C"),
        limitations=("Output verification relies on visible text/AX snapshot; secrets are never read back.",),
    ),
    AppProfile(
        key="mail",
        display_name="Apple Mail",
        aliases=("mail", "apple mail"),
        process_aliases=("mail", "com.apple.mail"),
        category="communication",
        grounding_order=("accessibility", "keyboard", "vision_ocr", "vlm", "coordinates"),
        shortcuts={
            "new_message": "command+n",
            "reply": "command+r",
            "reply_all": "command+shift+r",
            "forward": "command+shift+f",
            "send": "command+shift+d",
            "search": "command+option+f",
        },
        quirks=(
            "Send is a consequential action and always requires explicit approval even in autonomous mode.",
            "Prefer Gmail API integration over UI automation for reading/sending mail.",
        ),
        verified_workflows=("search inbox", "read thread", "compose draft", "send after approval"),
        limitations=("UI-driven send verification requires checking Sent mailbox; Gmail API is more reliable.",),
    ),
    AppProfile(
        key="calendar",
        display_name="Calendar",
        aliases=("calendar", "ical", "apple calendar"),
        process_aliases=("calendar", "ical"),
        category="productivity",
        grounding_order=("accessibility", "keyboard", "vision_ocr", "vlm", "coordinates"),
        shortcuts={
            "new_event": "command+n",
            "today": "command+t",
            "search": "command+f",
            "day_view": "command+1",
            "week_view": "command+2",
            "month_view": "command+3",
        },
        quirks=(
            "Creating events with attendees is an external side effect; approval required.",
            "Prefer Calendar API integration when credentials are configured.",
        ),
        verified_workflows=("switch view", "create local event", "search events"),
        limitations=("Attendee invitations cannot be verified without server-side API access.",),
    ),
    AppProfile(
        key="notes",
        display_name="Notes",
        aliases=("notes", "apple notes"),
        process_aliases=("notes",),
        category="productivity",
        grounding_order=("accessibility", "keyboard", "vision_ocr", "vlm", "coordinates"),
        shortcuts={
            "new_note": "command+n",
            "new_folder": "command+shift+n",
            "search": "command+option+f",
        },
        quirks=("Note body is AXTextArea; typed text can be verified via AX value when not sensitive.",),
        verified_workflows=("create note", "type note", "search notes"),
    ),
    AppProfile(
        key="textedit",
        display_name="TextEdit",
        aliases=("textedit", "text edit"),
        process_aliases=("textedit",),
        category="productivity",
        shortcuts={"new": "command+n", "save": "command+s", "open": "command+o"},
        quirks=("Plain text vs rich text modes differ; verify title/save state.",),
        verified_workflows=("create document", "type text", "save"),
    ),
    AppProfile(
        key="pages",
        display_name="Pages",
        aliases=("pages",),
        process_aliases=("pages",),
        category="productivity",
        shortcuts={"new": "command+n", "save": "command+s", "export_pdf": "command+option+shift+s"},
        quirks=("Canvas-based layout: AX coverage is partial; keyboard and menus preferred.",),
        verified_workflows=("create document", "type text", "export"),
        limitations=("Complex canvas objects require visual verification.",),
    ),
    AppProfile(
        key="numbers",
        display_name="Numbers",
        aliases=("numbers", "spreadsheets"),
        process_aliases=("numbers",),
        category="productivity",
        shortcuts={"new": "command+n", "save": "command+s", "table": "command+t"},
        quirks=("Cell editing uses AXGrid/table roles; verify cell values via AX or screenshot.",),
        verified_workflows=("open sheet", "edit cell", "save"),
        limitations=("Chart/canvas regions are not AX-accessible.",),
    ),
    AppProfile(
        key="excel",
        display_name="Microsoft Excel",
        aliases=("excel", "microsoft excel"),
        process_aliases=("microsoft excel",),
        category="productivity",
        shortcuts={"new": "command+n", "save": "command+s", "find": "command+f"},
        quirks=("Ribbon AX elements are dense; prefer keyboard navigation and name box.",),
        verified_workflows=("open workbook", "edit cell", "save"),
        limitations=("Some ribbon controls require OCR fallback.",),
    ),
    AppProfile(
        key="word",
        display_name="Microsoft Word",
        aliases=("word", "microsoft word"),
        process_aliases=("microsoft word",),
        category="productivity",
        shortcuts={"new": "command+n", "save": "command+s", "find": "command+f"},
        quirks=("Document body is AXTextArea; typing verification via AX may be delayed.",),
        verified_workflows=("open document", "type text", "save"),
        limitations=("Track-changes/dialog states may require visual confirmation.",),
    ),
    AppProfile(
        key="settings",
        display_name="System Settings",
        aliases=("system settings", "system preferences", "settings"),
        process_aliases=("system settings", "system preferences"),
        category="system_utilities",
        grounding_order=("accessibility", "vision_ocr", "vlm", "coordinates"),
        quirks=(
            "Changing system settings is consequential; approval is required and risky changes are blocked by policy.",
            "Sidebar rows are AXRow; search via AX query before scrolling.",
        ),
        verified_workflows=("open settings pane", "inspect current values"),
        limitations=("Security-sensitive toggles (FileVault, firewall, privacy grants) are intentionally not automated.",),
    ),
    AppProfile(
        key="generic",
        display_name="Generic macOS App",
        aliases=(),
        process_aliases=(),
        category="other",
        grounding_order=("accessibility", "vision_ocr", "vlm", "coordinates"),
        quirks=("Fallback profile: AX first, then Vision OCR, then optional VLM hint, then coordinates.",),
        limitations=("Unknown apps may have incomplete AX trees; verify via visual diff.",),
    ),
)


class CompatibilityRegistry:
    def __init__(self) -> None:
        self._by_alias: dict[str, AppProfile] = {}
        self._by_key: dict[str, AppProfile] = {}
        for profile in _PROFILES:
            self._by_key[profile.key] = profile
            self._by_alias[profile.key] = profile
            self._by_alias[profile.display_name.lower()] = profile
            for a in profile.aliases:
                self._by_alias[a.lower()] = profile
            for p in profile.process_aliases:
                self._by_alias[p.lower()] = profile

    def get(self, app_name: str) -> AppProfile:
        clean = (app_name or "").strip().lower()
        if clean in self._by_alias:
            return self._by_alias[clean]
        for alias, prof in self._by_alias.items():
            if alias and (alias in clean or clean in alias):
                return prof
        return self._by_key["generic"]

    def list_profiles(self) -> list[dict[str, Any]]:
        return [p.to_dict() for p in _PROFILES]

    def grounding_order(self, app_name: str) -> tuple[str, ...]:
        return self.get(app_name).grounding_order

    def shortcuts(self, app_name: str) -> dict[str, str]:
        return dict(self.get(app_name).shortcuts)


_DEFAULT_REGISTRY: CompatibilityRegistry | None = None


def get_compatibility_registry() -> CompatibilityRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = CompatibilityRegistry()
    return _DEFAULT_REGISTRY
