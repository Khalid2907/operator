from typing import Any

from app.computer.session_state import ComputerSessionState
from app.rag.embeddings import tokenize_multilingual
from app.tools.registry import ToolRegistry

# Semantic tool domains keep the 4B local model focused on ~8-12 tools instead of 52+
TOOL_DOMAINS: dict[str, dict[str, Any]] = {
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
    "browser_auto": {
        "triggers": {
            "http", "https", "www", "url", "website", "webpage", "web", "site", "page",
            "navigate", "browse", "browser", "search", "google", "duckduckgo", "wikipedia",
            "scrape", "extract", "link", "links", "dom", "html", "form", "title", "fill",
            "موقع", "نت", "بحث", "صفحه", "رابط", "لينك", "متصفح",
        },
        "tools": [
            "browser_navigate",
            "browser_search",
            "browser_read_page",
            "browser_click",
            "browser_fill",
            "browser_screenshot",
            "fetch_webpage",
            "extract_links",
        ],
    },
    "desktop_apps": {
        "triggers": {
            "app", "apps", "application", "applications", "open", "launch", "focus",
            "window", "windows", "safari", "chrome", "brave", "firefox", "arc",
            "calculator", "notes", "finder", "terminal", "tab", "shortcut", "hotkey",
            "cmd", "command", "notify", "notification", "clipboard", "copy", "paste",
            "افتح", "تطبيق", "برنامج", "تاب", "سفاري", "كروم",
        },
        "tools": [
            "focus_window",
            "open_application",
            "open_browser_tab",
            "open_url",
            "get_active_window",
            "list_windows",
            "list_running_apps",
            "press_shortcut",
            "send_notification",
            "set_clipboard",
        ],
    },
    "perception_ui": {
        "triggers": {
            "screen", "screenshot", "capture", "see", "look", "visible", "display",
            "ocr", "vision", "image", "png", "button", "click", "type", "press",
            "scroll", "accessibility", "tree", "element", "ui", "interface", "ground",
            "show", "where", "highlight", "point", "annotate", "guide", "here",
            "شاشه", "سكرين", "صوره", "زرار", "دوس", "اضغط", "اكتب", "فين", "وريني",
        },
        "tools": [
            "click_on_screen",
            "ground_ui_target",
            "annotate_screen",
            "get_active_window",
            "inspect_accessibility_tree",
            "find_ui_element",
            "click_element",
            "type_text",
            "press_key",
            "scroll",
            "capture_screen",
            "ocr_screenshot",
            "analyze_screen",
            "click_coordinates",
            "check_computer_permissions",
        ],
    },
    "system_info": {
        "triggers": {
            "system", "mac", "macbook", "hardware", "cpu", "ram", "memory", "disk",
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
            "profile", "know", "about", "project", "agency", "history", "fact",
            "افتكر", "ذاكره", "احفظ", "تعرف", "مشروع", "وكاله",
        },
        "tools": [
            "recall_memory",
            "save_memory",
            "save_structured_memory",
            "list_memories",
        ],
    },
    "rag": {
        "triggers": {
            "doc", "docs", "document", "documents", "knowledge", "rag", "summarize",
            "notes", "report", "workspace", "search", "index",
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

# Fallback core subset when a goal is generic / conversational
_FALLBACK_CORE = [
    "list_directory",
    "read_file",
    "recall_memory",
    "browser_search",
    "open_application",
    "get_system_info",
]

# Planner category -> tool router domains
_PLANNER_DOMAIN_MAP: dict[str, list[str]] = {
    "filesystem": ["filesystem"],
    "browser": ["browser_auto"],
    "desktop": ["desktop_apps", "perception_ui"],
}


class ToolRouter:
    """Dynamically selects the minimal high-relevance tool subset for each turn.

    Cutting 52+ schemas down to ~8-12 tools reduces prompt tokens by ~70-80% and
    significantly improves prefill latency and tool-selection precision on 4B models.
    """

    def __init__(self, registry: ToolRegistry, *, max_tools: int = 12) -> None:
        self.registry = registry
        self.max_tools = max(6, max_tools)

    def route(
        self,
        goal: str,
        *,
        session_state: ComputerSessionState | None = None,
        plan_categories: list[str] | None = None,
        extra_tools: set[str] | None = None,
    ) -> list[str]:
        """Return ordered registered tool names best matching the current goal and context."""
        available = set(self.registry.list_tools())
        if len(available) <= self.max_tools:
            return self.registry.list_tools()

        tokens = set(tokenize_multilingual(goal))
        lowered = goal.lower()
        if "http://" in lowered or "https://" in lowered:
            tokens.add("url")

        # Score each domain by trigger overlap
        domain_scores: list[tuple[str, int]] = []
        for domain, cfg in TOOL_DOMAINS.items():
            triggers: set[str] = cfg["triggers"]
            hits = len(tokens & triggers)
            if hits > 0:
                domain_scores.append((domain, hits))

        # Include domains requested by structured planner steps
        planned_domains: set[str] = set()
        for cat in plan_categories or []:
            planned_domains.update(_PLANNER_DOMAIN_MAP.get(cat, []))
        for dom in planned_domains:
            if not any(d == dom for d, _ in domain_scores):
                domain_scores.append((dom, 2))

        # Include active session domain continuity (e.g. follow-up "click that link")
        if session_state is not None:
            if session_state.last_browser_url and any(
                w in tokens for w in {"click", "link", "page", "fill", "read", "screenshot", "scroll", "back", "next"}
            ):
                domain_scores.append(("browser_auto", 2))
            if session_state.last_screenshot_path and any(
                w in tokens for w in {"ocr", "text", "analyze", "screenshot", "see", "image", "click"}
            ):
                domain_scores.append(("perception_ui", 2))

        # Deduplicate & sort domains by descending score
        merged_scores: dict[str, int] = {}
        for dom, sc in domain_scores:
            merged_scores[dom] = merged_scores.get(dom, 0) + sc
        ranked_domains = sorted(merged_scores.items(), key=lambda x: x[1], reverse=True)

        selected: list[str] = []

        def _add(name: str) -> None:
            if name in available and name not in selected:
                selected.append(name)

        # Always keep explicitly discovered/requested tools first
        for name in sorted(extra_tools or set()):
            _add(name)

        # Always include discover_tools escape hatch if registered
        if "discover_tools" in available:
            _add("discover_tools")

        if ranked_domains:
            # Take top 2 matching domains cleanly (prevents schema bloat on ambiguous words)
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
