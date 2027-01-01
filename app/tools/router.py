from typing import Any

from app.computer.session_state import ComputerSessionState
from app.computer.system_info import discover_applications
from app.rag.embeddings import tokenize_multilingual
from app.tools.registry import ToolRegistry

# Desktop-first semantic tool domains:
# Real macOS screen/app control is prioritized over headless background browser scraping!
TOOL_DOMAINS: dict[str, dict[str, Any]] = {
    "filesystem": {
        "triggers": {
            "file", "files", "folder", "folders", "directory", "dir", "workspace",
            "downloads", "download", "downloaded", "documents", "desktop",
            "read", "write", "create", "delete", "remove", "move", "rename", "copy",
            "organize", "organizing", "sort", "sorting", "tidy", "clean", "cleanup",
            "group", "categorize", "category", "categories", "duplicate", "duplicates",
            "rollback", "undo", "list", "inspect", "search", "find", "index",
            "pdf", "txt", "md", "csv", "json", "docx", "xlsx", "zip", "dmg",
            "ملف", "ملفات", "فولدر", "مجلد", "اقرا", "اعمل", "امسح", "انقل",
            "رتب", "تنظيم", "التنزيلات", "داونلودز", "الداونلودز", "مكرر",
        },
        "tools": [
            "plan_directory_organization",
            "execute_directory_organization",
            "inspect_directory",
            "list_directory",
            "search_files",
            "find_duplicate_files",
            "read_file",
            "create_directory",
            "create_file",
            "move_file",
            "rename_file",
            "copy_file",
            "delete_file",
            "rollback_organization",
            "filesystem_index_scan",
            "filesystem_search_index",
        ],
    },
    "desktop_screen": {
        "triggers": {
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
            "browser_fill",
            "browser_scroll",
            "browser_tabs",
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
            "audit_personal_memories",
            "get_factual_profile",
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
    "email": {
        "triggers": {
            "email", "emails", "gmail", "mail", "inbox", "thread", "threads",
            "draft", "drafts", "reply", "respond", "response", "client", "sent",
            "unanswered", "subject", "recipient", "cc", "bcc", "outreach",
            "ايميل", "اميل", "بريد", "الوارد", "مسوده", "رد", "عميل",
        },
        "tools": [
            "gmail_status",
            "gmail_search_threads",
            "gmail_read_thread",
            "gmail_create_reply_draft",
            "gmail_create_draft",
            "gmail_update_draft",
            "gmail_send_draft",
            "gmail_list_drafts",
            "gmail_connect",
            "gmail_disconnect",
        ],
    },
    "calendar": {
        "triggers": {
            "calendar", "schedule", "meeting", "meetings", "event", "events",
            "appointment", "invite", "invitation", "agenda",
            "تقويم", "اجتماع", "موعد", "مواعيد",
        },
        "tools": [
            "calendar_status",
            "calendar_list_events",
            "calendar_create_event",
            "gmail_connect",
        ],
    },
}

_FALLBACK_CORE = [
    "focus_window",
    "click_on_screen",
    "get_active_window",
    "check_computer_permissions",
    "list_directory",
    "inspect_directory",
    "get_system_info",
]

_PLANNER_DOMAIN_MAP: dict[str, list[str]] = {
    "filesystem": ["filesystem"],
    "browser": ["web_research"],
    "desktop": ["desktop_screen", "desktop_utilities"],
    "memory": ["memory"],
    "email": ["email"],
    "calendar": ["calendar"],
}

_APP_TOKENS_CACHE: set[str] | None = None


def _installed_app_tokens() -> set[str]:
    """Dynamically learn installed macOS app names once per process (cached for fast init)."""
    global _APP_TOKENS_CACHE
    if _APP_TOKENS_CACHE is not None:
        return _APP_TOKENS_CACHE
    try:
        names: set[str] = set()
        for app in discover_applications():
            for tok in tokenize_multilingual(app["name"]):
                if len(tok) >= 4:
                    names.add(tok)
        _APP_TOKENS_CACHE = names
        return names
    except Exception:
        return set()


class ToolRouter:
    """Dynamically selects the minimal high-relevance tool subset for each turn."""

    def __init__(self, registry: ToolRegistry, *, max_tools: int = 14) -> None:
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

        merged_scores: dict[str, int] = {}
        for domain, cfg in TOOL_DOMAINS.items():
            triggers: set[str] = cfg["triggers"]
            hits = len(tokens & triggers)
            if hits > 0:
                merged_scores[domain] = merged_scores.get(domain, 0) + hits

        # Strong filesystem boost for organizing/sorting/duplicates/downloads/folders
        fs_intent_words = {
            "organize", "organizing", "sort", "sorting", "downloads", "download",
            "downloaded", "folder", "folders", "directory", "duplicate", "duplicates",
            "rename", "rollback", "file", "files", "tidy", "cleanup", "move", "copy",
            "create", "read", "find", "search", "list", "delete",
            "رتب", "تنظيم", "التنزيلات", "داونلودز", "ملف", "ملفات", "مجلد", "فولدر",
        }
        has_file_ext = bool(
            __import__("re").search(
                r"\.[a-z0-9]{2,5}\b",
                lowered,
            )
        ) and not has_explicit_url
        fs_hits = len(tokens & fs_intent_words)
        if fs_hits > 0 or has_file_ext:
            merged_scores["filesystem"] = merged_scores.get("filesystem", 0) + (fs_hits * 3) + (4 if has_file_ext else 0)

        # Explicit desktop/screen action verbs vs filenames that happen to match macOS app names
        # (e.g. 'notes.txt' must NEVER trigger Notes.app desktop_screen routing!)
        desktop_action_words = {
            "click", "press", "type", "screen", "handoff", "discord", "whatsapp",
            "telegram", "spotify", "calculator", "safari", "chrome", "window",
            "screenshot", "capture", "accessibility", "button", "tab", "cursor",
            "دوس", "اضغط", "شاشه", "ديسكورد", "واتساب", "سفاري", "كروم",
        }
        explicit_app_launch = bool(
            __import__("re").search(
                r"\b(?:open|launch|focus|switch\s+to|close|quit)\s+(?:the\s+)?(?:app|application|finder|notes|discord|safari|chrome|calculator|terminal|spotify|whatsapp|telegram|slack|vscode|visual\s+studio\s+code|settings|mail|messages)\b",
                lowered,
            )
        )
        # Filter out ambiguous OS app names that collide with common file/folder nouns
        ambiguous_app_nouns = {"notes", "finder", "books", "photos", "music", "mail", "messages", "preview", "pages", "numbers", "text", "archive", "notes", "news", "home", "tips", "clock", "files"}
        effective_app_tokens = self._app_tokens - (ambiguous_app_nouns if (fs_hits > 0 or has_file_ext) and not explicit_app_launch else set())
        app_hits = len(tokens & effective_app_tokens)
        if app_hits > 0:
            merged_scores["desktop_screen"] = merged_scores.get("desktop_screen", 0) + (app_hits * 3)
        if explicit_app_launch:
            merged_scores["desktop_screen"] = merged_scores.get("desktop_screen", 0) + 6

        if (tokens & desktop_action_words) and not has_explicit_url:
            merged_scores.pop("web_research", None)

        # Strong email/calendar boost so email tasks prefer official Gmail/Calendar APIs
        # over clicking Mail.app on screen.
        email_intent_words = {
            "email", "emails", "gmail", "inbox", "thread", "draft", "drafts",
            "unanswered", "outreach", "ايميل", "بريد", "الوارد", "مسوده",
        }
        email_hits = len(tokens & email_intent_words)
        if email_hits > 0:
            merged_scores["email"] = merged_scores.get("email", 0) + (email_hits * 3)
            if not explicit_app_launch and not (tokens & desktop_action_words):
                merged_scores.pop("desktop_screen", None)

        cal_intent_words = {"calendar", "meeting", "meetings", "appointment", "invite", "invitation", "تقويم", "اجتماع", "موعد"}
        cal_hits = len(tokens & cal_intent_words)
        if cal_hits > 0:
            merged_scores["calendar"] = merged_scores.get("calendar", 0) + (cal_hits * 3)

        # When clear filesystem intent dominates without explicit GUI/desktop words,
        # suppress desktop_screen so local 4B models never try to click Finder for file tasks.
        if (
            merged_scores.get("filesystem", 0) >= 4
            and not explicit_app_launch
            and not (tokens & desktop_action_words)
            and not has_explicit_url
        ):
            merged_scores.pop("desktop_screen", None)
            merged_scores.pop("desktop_utilities", None)
            merged_scores.pop("rag", None)

        for cat in plan_categories or []:
            for dom in _PLANNER_DOMAIN_MAP.get(cat, []):
                merged_scores[dom] = merged_scores.get(dom, 0) + 2

        if session_state is not None:
            if session_state.last_screenshot_path and any(
                w in tokens for w in {"ocr", "text", "analyze", "screenshot", "see", "image", "click"}
            ):
                merged_scores["desktop_screen"] = merged_scores.get("desktop_screen", 0) + 2
                merged_scores["desktop_utilities"] = merged_scores.get("desktop_utilities", 0) + 2
            if (session_state.last_plan_id or session_state.last_executed_tx_id) and any(
                w in tokens for w in {"execute", "run", "proceed", "approve", "undo", "rollback", "confirm", "yes", "go"}
            ):
                merged_scores["filesystem"] = merged_scores.get("filesystem", 0) + 5
            if session_state.last_search_results and any(
                w in tokens for w in {"first", "second", "result", "link", "open", "click"}
            ):
                merged_scores["web_research"] = merged_scores.get("web_research", 0) + 4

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
