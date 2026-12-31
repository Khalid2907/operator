from typing import Any

from app.computer.session_state import ComputerSessionState
from app.computer.system_info import discover_applications
from app.rag.embeddings import tokenize_multilingual
from app.tools.registry import ToolRegistry

# Desktop-first semantic tool domains:
# Real macOS screen/app control is prioritized over headless background browser scraping!
TOOL_DOMAINS: dict[str, dict[str, Any]] = {
    "desktop_screen": {
        "triggers": {
            # Screen, clicking, typing, handoff, real apps & social/media services
            "screen", "handoff", "hand", "control", "click", "press", "type", "scroll",
            "button", "icon", "menu", "window", "windows", "app", "apps", "application",
            "open", "launch", "focus", "switch", "account", "chat", "message", "send",
            "play", "music", "video", "youtube", "discord", "whatsapp", "telegram",
            "spotify", "instagram", "twitter", "gmail", "mail", "messages", "notes",
            "notion", "figma", "slack", "finder", "calculator", "safari", "chrome",
            "brave", "firefox", "arc", "terminal", "vscode", "cursor", "xcode",
            "settings", "screenshot", "capture", "see", "look", "visible", "show",
            "where", "highlight", "point", "annotate", "guide", "here", "ocr",
            "vision", "accessibility", "tree", "element", "ui", "shortcut", "hotkey",
            "tab", "clipboard", "notify", "notification",
            "شاشه", "سكرين", "زرار", "دوس", "اضغط", "اكتب", "افتح", "تطبيق",
            "برنامج", "رساله", "ديسكورد", "واتساب", "تليجرام", "يوتيوب", "سفاري",
            "كروم", "فين", "وريني", "تحكم",
        },
        "tools": [
            "focus_window",
            "open_browser_tab",
            "click_on_screen",
            "type_text",
            "press_key",
            "scroll",
            "capture_screen",
            "inspect_accessibility_tree",
            "ground_ui_target",
            "annotate_screen",
            "check_computer_permissions",
        ],
    },
    "desktop_utilities": {
        "triggers": {
            "shortcut", "hotkey", "cmd", "command", "clipboard", "copy", "paste",
            "notify", "notification", "running", "active", "frontmost", "tab",
        },
        "tools": [
            "open_application",
            "open_browser_tab",
            "open_url",
            "get_active_window",
            "list_windows",
            "list_running_apps",
            "press_shortcut",
            "send_notification",
            "set_clipboard",
            "ocr_screenshot",
            "analyze_screen",
        ],
    },
    "filesystem": {
        "triggers": {
            "file", "files", "folder", "folders", "directory", "dir", "workspace",
            "read", "write", "create", "delete", "remove", "move", "rename", "copy",
            "organize", "list", "search", "find", "pdf", "txt", "md", "csv", "json",
            "index", "ملف", "ملفات", "فولدر", "مجلد", "اقرا", "اعمل", "امسح", "انقل",
        },
        "tools": [
            "list_directory",
            "read_file",
            "search_files",
            "create_directory",
            "create_file",
            "copy_file",
            "move_file",
            "delete_file",
            "filesystem_index_scan",
            "filesystem_search_index",
        ],
    },
    # Background headless browser ONLY for explicit web research / scraping / URL text extraction
    "web_research": {
        "triggers": {
            "http", "https", "www", "url", "webpage", "website", "scrape", "extract",
            "fetch", "research", "duckduckgo", "wikipedia", "html", "dom", "links",
            "navigate", "browse", "title", "article", "news",
            "موقع", "صفحه", "رابط", "لينك", "بحث",
        },
        "tools": [
            "browser_navigate",
            "browser_search",
            "browser_read_page",
            "browser_click",
            "browser_screenshot",
            "fetch_webpage",
            "extract_links",
        ],
    },
    "system_info": {
        "triggers": {
            "system", "mac", "macbook", "hardware", "cpu", "ram", "disk",
            "storage", "battery", "macos", "version", "specs", "installed", "permissions",
            "tcc", "status", "resources", "process", "processes",
            "جهاز", "ماك", "رام", "مساحه", "مواصفات", "صلاحيات",
        },
        "tools": [
            "get_system_info",
            "check_computer_permissions",
            "list_applications",
            "get_active_window",
            "list_windows",
            "list_running_apps",
        ],
    },
    "network": {
        "triggers": {
            "network", "wifi", "wi-fi", "ssid", "ping", "internet", "ip", "dns",
            "connection", "reachable", "router", "host", "latency",
            "نت", "وايفاي", "شبكه", "بينج",
        },
        "tools": [
            "ping_host",
            "get_network_info",
            "scan_wifi_networks",
        ],
    },
    "memory": {
        "triggers": {
            "remember", "memory", "memories", "recall", "forget", "save", "preference",
            "profile", "know", "about", "project", "agency", "history", "fact", "who",
            "conversation", "conversations", "past", "earlier", "before", "style",
            "voice", "chatgpt", "discussed", "talked",
            "افتكر", "ذاكره", "احفظ", "تعرف", "مشروع", "وكاله", "كلامنا", "اسلوبي",
        },
        "tools": [
            "recall_memory",
            "search_past_conversations",
            "get_personal_voice_profile",
            "save_memory",
            "save_structured_memory",
            "list_memories",
        ],
    },
    "manual_handoff": {
        "triggers": {
            "login", "signin", "password", "passcode", "2fa", "otp", "captcha",
            "payment", "checkout", "billing", "تسجيل", "باسورد",
        },
        "tools": [
            "request_human_handoff",
            "get_active_window",
            "check_computer_permissions",
        ],
    },
    "rag": {
        "triggers": {
            "doc", "docs", "document", "documents", "knowledge", "rag", "summarize",
            "notes", "report", "workspace", "index",
            "مستند", "مستندات", "ملخص",
        },
        "tools": [
            "search_knowledge_base",
            "index_workspace_documents",
            "read_file",
            "list_directory",
        ],
    },
}

# Fallback core prioritizes REAL desktop control & local tools (NO headless browser,
# NO request_human_handoff or recall_memory spam on vague conversational prompts!).
_FALLBACK_CORE = [
    "focus_window",
    "click_on_screen",
    "get_active_window",
    "check_computer_permissions",
    "list_directory",
    "get_system_info",
]

_PLANNER_DOMAIN_MAP: dict[str, list[str]] = {
    "filesystem": ["filesystem"],
    "browser": ["web_research"],
    "desktop": ["desktop_screen", "desktop_utilities"],
}


def _installed_app_tokens() -> set[str]:
    """Dynamically learn installed macOS app names so any app routes to real desktop control."""
    try:
        names = set()
        for app in discover_applications():
            for tok in tokenize_multilingual(app["name"]):
                if len(tok) >= 4:
                    names.add(tok)
        return names
    except Exception:
        return set()


class ToolRouter:
    """Dynamically selects the minimal high-relevance tool subset for each turn.

    Prioritizes REAL macOS desktop/screen control for apps, clicking, messaging, and
    logged-in workflows, reserving headless `browser_*` strictly for read-only web research.
    """

    def __init__(self, registry: ToolRegistry, *, max_tools: int = 12) -> None:
        self.registry = registry
        self.max_tools = max(6, max_tools)
        self._app_tokens = _installed_app_tokens()

    def route(
        self,
        goal: str,
        *,
        session_state: ComputerSessionState | None = None,
        plan_categories: list[str] | None = None,
        extra_tools: set[str] | None = None,
    ) -> list[str]:
        available = set(self.registry.list_tools())
        if len(available) <= self.max_tools:
            return self.registry.list_tools()

        tokens = set(tokenize_multilingual(goal))
        lowered = goal.lower()
        has_explicit_url = ("http://" in lowered) or ("https://" in lowered)
        if has_explicit_url:
            tokens.add("url")

        # Score each domain by trigger overlap
        merged_scores: dict[str, int] = {}
        for domain, cfg in TOOL_DOMAINS.items():
            triggers: set[str] = cfg["triggers"]
            hits = len(tokens & triggers)
            if hits > 0:
                merged_scores[domain] = merged_scores.get(domain, 0) + hits

        # Mentioning ANY installed macOS desktop app strongly boosts real desktop screen control!
        app_hits = len(tokens & self._app_tokens)
        if app_hits > 0:
            merged_scores["desktop_screen"] = merged_scores.get("desktop_screen", 0) + (app_hits * 3)

        # If user asks to click/type/open an app/message/switch account, suppress headless browser
        # so the 4B model NEVER falls back to an invisible logged-out temp Chrome!
        desktop_action_words = {
            "click", "press", "type", "screen", "handoff", "discord", "whatsapp",
            "telegram", "spotify", "notes", "finder", "calculator", "account",
            "chat", "message", "send", "switch", "دوس", "اضغط", "شاشه", "ديسكورد", "واتساب",
        }
        if (tokens & desktop_action_words) and not has_explicit_url:
            merged_scores.pop("web_research", None)

        # Include domains requested by structured planner steps
        for cat in plan_categories or []:
            for dom in _PLANNER_DOMAIN_MAP.get(cat, []):
                merged_scores[dom] = merged_scores.get(dom, 0) + 2

        # Include active session domain continuity
        if session_state is not None:
            if session_state.last_screenshot_path and any(
                w in tokens for w in {"ocr", "text", "analyze", "screenshot", "see", "image", "click"}
            ):
                merged_scores["desktop_screen"] = merged_scores.get("desktop_screen", 0) + 2
                merged_scores["desktop_utilities"] = merged_scores.get("desktop_utilities", 0) + 2

        ranked_domains = sorted(merged_scores.items(), key=lambda x: x[1], reverse=True)

        selected: list[str] = []

        def _add(name: str) -> None:
            if name in available and name not in selected:
                selected.append(name)

        for name in sorted(extra_tools or set()):
            _add(name)

        if "discover_tools" in available:
            _add("discover_tools")
        if "read_skill" in available:
            _add("read_skill")

        if ranked_domains:
            for dom, _ in ranked_domains[:2]:
                for tname in TOOL_DOMAINS[dom]["tools"]:
                    if len(selected) >= self.max_tools:
                        break
                    _add(tname)
                if len(selected) >= self.max_tools:
                    break
        else:
            for tname in _FALLBACK_CORE:
                if len(selected) >= self.max_tools:
                    break
                _add(tname)

        return selected

    def search_tools(self, query: str, *, limit: int = 8) -> list[dict[str, str]]:
        """Search all registered tools by name, description, or domain (powers discover_tools)."""
        tokens = set(tokenize_multilingual(query))
        scored: list[tuple[int, str, str]] = []

        for name in self.registry.list_tools():
            if name == "discover_tools":
                continue
            spec = self.registry.get_spec(name)
            if spec is None:
                continue
            hay = set(tokenize_multilingual(f"{name.replace('_', ' ')} {spec.description}"))
            score = len(tokens & hay) * 2
            for dom, cfg in TOOL_DOMAINS.items():
                if name in cfg["tools"] and (tokens & cfg["triggers"] or dom in tokens):
                    score += 3
            if score > 0:
                scored.append((score, name, spec.description))

        scored.sort(key=lambda item: (-item[0], item[1]))
        return [{"name": n, "description": d} for _, n, d in scored[:limit]]
