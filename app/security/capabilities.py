"""Capability inference and user-visible approval previews.

Capabilities describe *effects* (not just risk labels). They are used by
PermissionChecker to force fresh human approval for consequential actions even in
autonomous mode, and previews bind approvals to a digest of the exact action.
"""

from __future__ import annotations

from typing import Any

from app.security.redactor import get_default_redactor

_CATEGORY_CAPABILITY: dict[str, str] = {
    "screen_observation": "screen_read",
    "accessibility": "screen_read",
    "browser_interaction": "browser_control",
    "filesystem_read": "filesystem_read",
    "filesystem_write": "filesystem_write",
    "filesystem_delete": "filesystem_delete",
    "app_launch": "app_launch",
    "input_control": "ui_control",
    "downloads": "downloads",
    "shell_execution": "shell_execution",
    "system_config": "system_config",
}

_NAME_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "click_on_screen": ("ui_control",),
    "click_element": ("ui_control",),
    "click_coordinates": ("ui_control",),
    "type_text": ("ui_control",),
    "press_key": ("ui_control",),
    "press_shortcut": ("ui_control",),
    "scroll": ("ui_control",),
    "execute_command_line": ("ui_control",),
    "set_clipboard": ("clipboard",),
    "copy_file": ("filesystem_write",),
    "move_file": ("filesystem_write",),
    "rename_file": ("filesystem_write",),
    "create_file": ("filesystem_write",),
    "create_directory": ("filesystem_write",),
    "delete_file": ("destructive", "filesystem_delete"),
    "rollback_organization": ("filesystem_write",),
    "execute_directory_organization": ("filesystem_write",),
    "browser_fill": ("browser_control",),
    "browser_click": ("browser_control",),
    "browser_navigate": ("browser_control",),
    "browser_tabs": ("browser_control", "ui_control"),
    "browser_scroll": ("browser_control",),
    "browser_upload_file": ("browser_control",),
    "browser_download_file": ("downloads",),
    "open_application": ("app_launch",),
    "focus_window": ("app_launch",),
    "open_browser_tab": ("app_launch", "browser_control"),
    "open_url": ("app_launch",),
    "send_notification": (),
    "capture_screen": ("screen_read",),
    "analyze_screen": ("screen_read",),
    "gmail_send_draft": ("external_send",),
    "gmail_send_email": ("external_send",),
    "gmail_disconnect": ("credential_access",),
    "calendar_create_event": ("external_submit",),
}

# Tools whose approval preview should be generated even if spec does not provide one.
_PREVIEW_TOOLS: frozenset[str] = frozenset(
    {
        "execute_command_line",
        "browser_fill",
        "browser_click",
        "click_on_screen",
        "click_element",
        "click_coordinates",
        "type_text",
        "press_key",
        "press_shortcut",
        "scroll",
        "delete_file",
        "move_file",
        "rename_file",
        "create_file",
        "create_directory",
        "copy_file",
        "execute_directory_organization",
        "rollback_organization",
        "open_application",
        "focus_window",
        "open_browser_tab",
        "open_url",
        "set_clipboard",
        "gmail_send_email",
        "gmail_create_draft",
        "gmail_create_reply_draft",
        "gmail_update_draft",
        "gmail_send_draft",
        "gmail_disconnect",
        "calendar_create_event",
        "browser_upload_file",
        "browser_download_file",
    }
)


_READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "fetch_webpage",
        "extract_links",
        "get_system_info",
        "check_computer_permissions",
        "list_applications",
        "get_active_window",
        "list_windows",
        "capture_screen",
        "ocr_screenshot",
        "ground_ui_target",
        "analyze_screen",
        "inspect_accessibility_tree",
        "find_ui_element",
        "annotate_screen",
        "request_human_handoff",
        "browser_search",
        "browser_read_page",
        "browser_screenshot",
        "browser_wait_for",
        "browser_semantic_snapshot",
        "browser_auth_check",
        "get_app_profile",
        "filesystem_index_scan",
        "filesystem_search_index",
        "get_active_app",
        "list_running_apps",
        "take_screenshot",
        "ping_host",
        "get_network_info",
        "scan_wifi_networks",
        "plan_directory_organization",
        "set_navigation_mode",
        "gmail_status",
        "gmail_search_threads",
        "gmail_read_thread",
        "gmail_list_drafts",
        "calendar_status",
        "calendar_list_events",
    }
)


def infer_capabilities(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    permission_category: str | None = None,
    *,
    read_only: bool = False,
) -> tuple[str, ...]:
    """Return effect capabilities for a tool call, including argument-dependent ones."""
    args = arguments or {}
    if read_only or tool_name in _READ_ONLY_TOOLS:
        if permission_category == "browser_interaction":
            return ("browser_read",)
        mapped = _CATEGORY_CAPABILITY.get(permission_category or "")
        if mapped in {"screen_read", "filesystem_read", "browser_read", "memory_read"}:
            return (mapped,)
        return ()
    caps: list[str] = list(_NAME_CAPABILITIES.get(tool_name, ()))
    if not caps and permission_category:
        mapped = _CATEGORY_CAPABILITY.get(permission_category)
        if mapped:
            caps.append(mapped)

    # Argument-dependent effects.
    if tool_name == "browser_fill" and bool(args.get("submit")):
        caps.append("external_submit")
    if tool_name == "browser_upload_file":
        caps.append("sensitive_upload" if args.get("sensitive", True) else "browser_control")
    raw_cmd = str(args.get("command_line") or "").lower()
    if tool_name == "execute_command_line":
        if any(w in raw_cmd for w in ("\\nopen ", " open http", " open \"http")):
            caps.append("app_launch")
    if tool_name in {"gmail_send_email", "gmail_send_draft"}:
        caps.append("external_send")
    if tool_name == "calendar_create_event":
        caps.append("external_submit")
    return tuple(dict.fromkeys(caps))


def _text_preview(value: Any, limit: int = 600) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_preview(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    explicit_verification: bool = False,
) -> dict[str, Any]:
    """Build a human-verifiable approval preview for consequential actions.

    Returns an empty dict for routine read-only tools. Secrets are redacted via the
    shared redactor; password-like form fields are always masked.
    """
    args = arguments or {}
    redactor = get_default_redactor()
    preview: dict[str, Any] = {}

    if tool_name in {
        "gmail_send_email",
        "gmail_create_draft",
        "gmail_create_reply_draft",
        "gmail_update_draft",
        "gmail_send_draft",
    }:
        preview["action"] = tool_name.replace("_", " ")
        for key in ("to", "cc", "bcc", "subject", "thread_id", "draft_id"):
            if args.get(key):
                preview[key] = redactor.redact_value(args.get(key))
        if "body" in args:
            preview["body"] = redactor.redact_text(_text_preview(args.get("body"), 4000))
        if "body_text" in args:
            preview["body"] = redactor.redact_text(_text_preview(args.get("body_text"), 4000))
        return preview

    if tool_name == "calendar_create_event":
        for key in ("summary", "start", "end", "timezone", "location", "attendees"):
            if key in args and args.get(key) not in (None, "", []):
                preview[key] = redactor.redact_value(args[key])
        if args.get("description"):
            preview["description"] = redactor.redact_text(_text_preview(args["description"], 1500))
        return preview

    if tool_name == "browser_upload_file":
        preview["action"] = "upload file"
        preview["path"] = redactor.redact_value(args.get("path") or args.get("file_path") or "")
        preview["selector"] = args.get("selector", "")
        preview["sensitive"] = bool(args.get("sensitive", True))
        return preview

    if tool_name == "browser_fill":
        selector = str(args.get("selector") or "")
        preview["action"] = "fill + submit" if args.get("submit") else "fill field"
        preview["selector"] = selector
        sensitive_selector = any(
            w in selector.lower() for w in ("password", "passwd", "secret", "token", "otp", "cvv")
        )
        text_val = str(args.get("text") or "")
        preview["text"] = "••••••••" if sensitive_selector else redactor.redact_text(_text_preview(text_val, 300))
        if args.get("submit"):
            preview["submit"] = True
        return preview

    if tool_name == "execute_command_line":
        cmd = str(args.get("command_line") or "")
        preview["action"] = "run computer command lines"
        preview["command_line"] = redactor.redact_text(_text_preview(cmd, 1200))
        return preview

    if tool_name in _NAME_CAPABILITIES and _NAME_CAPABILITIES[tool_name]:
        preview["action"] = tool_name.replace("_", " ")
        for key in (
            "app_name",
            "target",
            "query",
            "selector",
            "path",
            "source",
            "destination",
            "plan_id",
            "key",
            "shortcut",
            "modifiers",
            "url",
            "x",
            "y",
            "element_id",
            "text",
        ):
            if key in args and args[key] not in (None, "", []):
                value = args[key]
                if key == "text":
                    preview["text"] = redactor.redact_text(_text_preview(value, 200))
                else:
                    preview[key] = redactor.redact_value(value)
        return preview

    if explicit_verification:
        preview["action"] = tool_name.replace("_", " ")
        preview["arguments"] = redactor.redact_value(
            {k: (_text_preview(v, 120) if isinstance(v, str) else v) for k, v in args.items()}
        )
    return preview
