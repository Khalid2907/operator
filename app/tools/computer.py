import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.computer.controllers import ApplicationController, BrowserController, DesktopController
from app.computer.engine import ComputerUseEngine, ComputerUseError, EngineConfig
from app.computer.command_grammar import (
    CommandExecutor,
    NORM1000,
    execute_command_lines,
)
from app.computer.fs_index import FilesystemIndex
from app.computer.handoff import HandoffController
from app.computer.navigation_mode import NavigationController, NavigationMode
from app.computer.perception import PerceptionEngine
from app.computer.system_info import (
    collect_hardware_and_os,
    collect_resource_usage,
    detect_browsers,
    discover_applications,
)
from app.fs.scope import FileScope
from app.tools.registry import ToolRegistry, ToolSpec


class EmptyComputerArgs(BaseModel):
    pass


class ListApplicationsArgs(BaseModel):
    category: str = Field(
        default="",
        description="Optional filter: browsers, development, design, productivity, communication, ai_assistants, file_management, system_utilities, media.",
    )


class ListWindowsArgs(BaseModel):
    on_screen_only: bool = Field(default=True, description="Only list currently visible on-screen windows.")


class CaptureScreenArgs(BaseModel):
    filename: str = Field(default="", description="Optional relative PNG path inside workspace.")
    window_id: int | None = Field(default=None, description="Optional CGWindow ID from list_windows.")
    region: list[int] | None = Field(
        default=None,
        description="Optional [x, y, width, height] capture region in screen points.",
    )


class OcrScreenshotArgs(BaseModel):
    image_path: str = Field(..., min_length=1, description="Relative PNG path inside workspace.")
    fast: bool = Field(default=True, description="Use fast Apple Vision recognition (~200ms, default).")


class GroundTargetArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=200, description="Visible button/text label to locate.")
    app_name: str = Field(default="", description="Optional target macOS app name.")
    role: str = Field(default="", description="Optional AX role filter (e.g. 'AXButton').")
    image_path: str = Field(default="", description="Optional existing workspace screenshot PNG to search via OCR.")
    allow_vlm_fallback: bool = Field(default=False, description="Allow slower local Qwen vision hint if AX and OCR miss.")


class AnalyzeScreenArgs(BaseModel):
    image_path: str = Field(..., min_length=1, description="Relative PNG path inside workspace.")
    prompt: str = Field(
        default="Describe what application is open, visible text, and main interactive UI controls.",
        min_length=1,
        max_length=1000,
    )
    model: str = Field(default="", description="Optional Ollama vision model override (e.g. 'qwen3.5:4b').")


class InspectTreeArgs(BaseModel):
    app_name: str = Field(default="", description="Target app name (defaults to frontmost app).")
    max_depth: int = Field(default=10, ge=1, le=25)
    max_nodes: int = Field(default=200, ge=10, le=600)
    interactive_only: bool = Field(default=True)


class FindElementArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=200, description="Text label to search for in UI elements.")
    app_name: str = Field(default="", description="Target app name (defaults to frontmost app).")
    role: str = Field(default="", description="Optional AX role filter such as 'AXButton' or 'AXTextField'.")


class FocusWindowArgs(BaseModel):
    app_name: str = Field(..., min_length=1, max_length=80, description="Application name to focus or open.")


class ClickElementArgs(BaseModel):
    element_id: str = Field(default="", description="AX element path ID from inspect_accessibility_tree (e.g. 'w0.2.1').")
    query: str = Field(default="", description="Semantic label query if element_id is not specified.")
    app_name: str = Field(default="", description="Target app name (defaults to frontmost app).")
    role: str = Field(default="", description="Optional AX role filter.")


class ClickCoordinatesArgs(BaseModel):
    x: float = Field(..., ge=0, description="Horizontal screen coordinate in logical points.")
    y: float = Field(..., ge=0, description="Vertical screen coordinate in logical points.")
    button: str = Field(default="left", description="'left' or 'right'.")
    clicks: int = Field(default=1, ge=1, le=3)


class ClickOnScreenArgs(BaseModel):
    target: str = Field(..., min_length=1, max_length=200, description="Visible button, link, or label text on screen to locate and click.")
    app_name: str = Field(default="", max_length=80, description="Optional macOS app name to focus/search.")
    role: str = Field(default="", max_length=60, description="Optional AX role filter such as 'AXButton'.")
    double_click: bool = Field(default=False, description="Double-click instead of single-click.")


class AnnotateScreenArgs(BaseModel):
    label: str = Field(..., min_length=1, max_length=120, description="Short guidance caption displayed above the highlight.")
    x: float = Field(..., ge=0, description="Horizontal coordinate in logical screen points.")
    y: float = Field(..., ge=0, description="Vertical coordinate in logical screen points.")
    width: float = Field(default=0, ge=0, description="Optional box width in points (0 draws a pulsing target ring).")
    height: float = Field(default=0, ge=0, description="Optional box height in points.")
    duration_ms: int = Field(default=4000, ge=800, le=15000, description="How long to display the on-screen annotation.")


class RequestHumanHandoffArgs(BaseModel):
    reason: str = Field(
        ...,
        min_length=1,
        max_length=600,
        description=(
            "Short blocker reason ONLY for mid-task login, password, 2FA, CAPTCHA, or payment steps. "
            "NEVER call this tool to greet, report readiness, or ask what task the user wants."
        ),
    )


class TypeTextArgs(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000, description="Unicode text to type into the focused field.")
    multiline_safe: bool = Field(
        default=False,
        description="Send Shift+Return for newlines so multi-line chat messages do not submit early.",
    )
    app_name: str = Field(default="", max_length=80, description="Optional app to focus before typing.")
    target: str = Field(default="", max_length=200, description="Optional visible field label to click before typing.")
    sensitive: bool = Field(default=False, description="Mark password/secret input so it is never read back or logged.")


class PressKeyArgs(BaseModel):
    key: str = Field(..., min_length=1, max_length=20, description="Key name (e.g. 'return', 'tab', 'escape', 't', 'up').")
    modifiers: list[str] = Field(default_factory=list, description="Optional modifiers: command, shift, option, control.")
    app_name: str = Field(default="", max_length=80, description="Optional app to focus before pressing the key.")


class ScrollArgs(BaseModel):
    dx: int = Field(default=0, ge=-50, le=50)
    dy: int = Field(default=-5, ge=-50, le=50, description="Negative scrolls down, positive scrolls up.")
    x: float | None = Field(default=None, ge=0)
    y: float | None = Field(default=None, ge=0)
    app_name: str = Field(default="", max_length=80, description="Optional app to focus/observe before scrolling.")


class ExecuteCommandLineArgs(BaseModel):
    command_line: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        description="One or more Freefall command lines (click, type, press, scroll, drag, open, wait, say, done, task add|activate|done, point X Y, circle/arrow/highlight/clear, press #N, ...).",
    )
    space: str = Field(
        default="pixels",
        description="Coordinate space: 'pixels' (screenshot pixels) or 'norm1000' (0-1000 grid, e.g. Gemini/Qwen-VL).",
    )
    width: int | None = Field(default=None, ge=0, description="Frame width in pixels (required for norm1000).")
    height: int | None = Field(default=None, ge=0, description="Frame height in pixels (required for norm1000).")
    element_table: str = Field(
        default="",
        description="Optional JSON dict mapping element ids to Accessibility elements (from inspect_accessibility_tree) for press #N / type #N / focus #N.",
    )


class SetNavigationModeArgs(BaseModel):
    mode: str = Field(
        ...,
        description="Navigation mode: 'dry-run', 'background', 'drive', or 'guide' (Guide shows/draws but never clicks or types).",
    )


class BrowserNavigateArgs(BaseModel):
    url: str = Field(..., min_length=8, max_length=2048, description="Public http:// or https:// URL.")


class BrowserSearchArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=400)
    engine: str = Field(default="duckduckgo", description="'duckduckgo' or 'wikipedia'.")


class BrowserClickArgs(BaseModel):
    selector: str = Field(default="", description="CSS selector to click.")
    text: str = Field(default="", description="Visible link/button text to click if selector is omitted.")


class BrowserFillArgs(BaseModel):
    selector: str = Field(..., min_length=1, description="CSS selector of the input field.")
    value: str = Field(..., max_length=2000)
    submit: bool = Field(default=False, description="Press Enter after filling.")


class BrowserReadPageArgs(BaseModel):
    max_chars: int = Field(default=6000, ge=200, le=20000)


class BrowserScreenshotArgs(BaseModel):
    filename: str = Field(default="", description="Optional relative PNG path inside workspace.")
    full_page: bool = Field(default=False)


class BrowserScrollArgs(BaseModel):
    dy: int = Field(default=500, ge=-4000, le=4000, description="Vertical pixels to scroll (positive=down, negative=up).")


class BrowserTabsArgs(BaseModel):
    action: str = Field(default="list", description="'list', 'new', or 'switch'.")
    url: str = Field(default="", description="Optional URL when action='new'.")
    index: int = Field(default=0, ge=0, description="Tab index when action='switch'.")


class BrowserWaitForArgs(BaseModel):
    url_contains: str = Field(default="", max_length=500, description="Wait until current URL contains this text.")
    text_contains: str = Field(default="", max_length=500, description="Wait until page text contains this text.")
    selector: str = Field(default="", max_length=500, description="Wait until this CSS selector appears.")
    timeout_ms: int = Field(default=8000, ge=200, le=60000)


class BrowserSemanticSnapshotArgs(BaseModel):
    max_elements: int = Field(default=40, ge=1, le=120, description="Maximum interactive elements to return.")


class BrowserUploadFileArgs(BaseModel):
    selector: str = Field(..., min_length=1, max_length=500, description="CSS selector of the <input type=file> element.")
    path: str = Field(..., min_length=1, max_length=1000, description="Local file path to upload (requires fresh approval).")


class BrowserDownloadFileArgs(BaseModel):
    selector: str = Field(default="", max_length=500, description="CSS selector of the download link/button.")
    text: str = Field(default="", max_length=200, description="Visible link/button text if selector is omitted.")
    filename: str = Field(default="", max_length=200, description="Optional filename saved under workspace downloads/.")
    timeout_ms: int = Field(default=20000, ge=1000, le=120000)


class ComputerSessionControlArgs(BaseModel):
    action: str = Field(..., description="'status', 'pause', 'resume', or 'cancel'.")
    instruction: str = Field(default="", max_length=500, description="Optional resume instruction.")


class GetAppProfileArgs(BaseModel):
    app_name: str = Field(default="", max_length=80, description="Application name (empty lists all profiles).")


class FilesystemIndexScanArgs(BaseModel):
    directory: str = Field(default=".", description="Authorized directory path to index (defaults to workspace).")
    max_files: int = Field(default=1000, ge=1, le=5000)


class FilesystemSearchIndexArgs(BaseModel):
    filename: str = Field(default="")
    extension: str = Field(default="")
    directory: str = Field(default="")
    content_query: str = Field(default="")
    keywords: str = Field(default="")
    modified_since: str = Field(default="", description="ISO-8601 UTC date/time cutoff, e.g. '2026-12-01'.")
    limit: int = Field(default=25, ge=1, le=100)


class CopyFileArgs(BaseModel):
    source: str = Field(..., min_length=1, description="Relative source path inside workspace.")
    destination: str = Field(..., min_length=1, description="Relative destination path inside workspace.")


class DeleteFileArgs(BaseModel):
    path: str = Field(..., min_length=1, description="Relative path inside workspace to delete (requires approval).")


def register_computer_tools(
    registry: ToolRegistry,
    *,
    workspace_root: Path,
    perception: PerceptionEngine,
    desktop: DesktopController,
    browser: BrowserController,
    fs_index: FilesystemIndex,
    scope: FileScope | None = None,
    handoff: HandoffController | None = None,
    navigation: NavigationController | None = None,
    on_overlay: Callable[[dict[str, Any]], None] | None = None,
    cua: ComputerUseEngine | None = None,
) -> ComputerUseEngine:
    """Register Rivo's computer-use perception, SkyDive handoff/overlay, browser, and index tools."""
    root = workspace_root.resolve()
    active_scope = scope or FileScope(workspace=root)
    app_ctrl = ApplicationController(perception, desktop)

    # Freefall-style navigation mode (Dry-run / Background / Drive / Guide) gates
    # every mutating computer-use action, and the grammar executor runs command lines.
    # Always reuse the runtime's single controller when provided so event listeners and
    # handoff state share one source of truth.
    if navigation is None:
        navigation = NavigationController(initial_mode="background")
        if handoff is not None:
            handoff.set_navigation_controller(navigation)

        def _forward_navigation(change: Any) -> None:
            if on_overlay is not None:
                on_overlay(
                    {
                        "type": "navigation_mode_changed",
                        "prev_mode": change.prev_mode,
                        "new_mode": change.new_mode,
                        "reason": change.reason,
                        "generation": change.generation,
                    }
                )

        navigation.subscribe(_forward_navigation)
    else:
        if handoff is not None:
            handoff.set_navigation_controller(navigation)
        if on_overlay is not None:
            def _forward_shared_navigation(change: Any) -> None:
                on_overlay(
                    {
                        "type": "navigation_mode_changed",
                        "prev_mode": change.prev_mode,
                        "new_mode": change.new_mode,
                        "reason": change.reason,
                        "generation": change.generation,
                    }
                )

            navigation.subscribe(_forward_shared_navigation)
    if cua is None:
        cua = ComputerUseEngine(
            perception,
            desktop,
            browser=browser,
            navigation=navigation,
            handoff=handoff,
            overlay_callback=on_overlay,
            config=EngineConfig.from_env(),
        )
    else:
        cua.navigation = navigation
        cua.handoff = handoff
        cua.browser = browser
        if on_overlay is not None:
            cua._overlay_callback = on_overlay
    grammar = CommandExecutor(desktop=desktop, perception=perception, navigation=navigation)

    def _emit_overlay(
        *,
        x: float,
        y: float,
        label: str,
        width: float = 0.0,
        height: float = 0.0,
        color: str = "#38bdf8",
        duration_ms: int = 3200,
    ) -> None:
        if on_overlay is not None:
            on_overlay(
                {
                    "type": "overlay_highlight",
                    "x": x,
                    "y": y,
                    "width": width,
                    "height": height,
                    "label": label,
                    "color": color,
                    "duration_ms": duration_ms,
                }
            )

    def get_system_info() -> dict[str, Any]:
        apps = discover_applications()
        return {
            "hardware_os": collect_hardware_and_os(),
            "resources": collect_resource_usage(),
            "browsers": detect_browsers(apps),
            "installed_app_count": len(apps),
        }

    def check_computer_permissions() -> dict[str, Any]:
        return perception.check_permissions(prompt=False)

    def list_applications(category: str = "") -> dict[str, Any]:
        apps = discover_applications()
        cat = category.strip().lower()
        if cat:
            apps = [a for a in apps if a["category"] == cat]
        return {
            "count": len(apps),
            "applications": [
                {
                    "name": a["name"],
                    "category": a["category"],
                    "version": a["version"],
                    "bundle_id": a["bundle_id"],
                }
                for a in apps
            ],
        }

    def get_active_window() -> dict[str, Any]:
        return perception.get_active_window()

    def list_windows(on_screen_only: bool = True) -> dict[str, Any]:
        return perception.list_windows(on_screen_only=on_screen_only)

    def capture_screen(
        filename: str = "",
        window_id: int | None = None,
        region: list[int] | None = None,
    ) -> dict[str, Any]:
        reg_tuple: tuple[int, int, int, int] | None = None
        if region is not None:
            if len(region) != 4:
                raise ValueError("region must have exactly 4 integers: [x, y, width, height].")
            reg_tuple = (int(region[0]), int(region[1]), int(region[2]), int(region[3]))
        if on_overlay is not None:
            on_overlay({"type": "overlay_capture_pause", "paused": True})
        try:
            return perception.capture_screen(filename=filename, window_id=window_id, region=reg_tuple)
        finally:
            if on_overlay is not None:
                on_overlay({"type": "overlay_capture_pause", "paused": False})

    def ocr_screenshot(image_path: str, fast: bool = True) -> dict[str, Any]:
        return perception.ocr_screenshot(image_path, fast=fast)

    def ground_ui_target(
        query: str,
        app_name: str = "",
        role: str = "",
        image_path: str = "",
        allow_vlm_fallback: bool = False,
    ) -> dict[str, Any]:
        return perception.ground_target(
            query,
            app_name=app_name or None,
            role=role or None,
            image_path=image_path,
            allow_vlm_fallback=allow_vlm_fallback,
        )

    def analyze_screen(
        image_path: str,
        prompt: str = "Describe what application is open, visible text, and main interactive UI controls.",
        model: str = "",
    ) -> dict[str, Any]:
        return perception.analyze_image_with_vlm(image_path, prompt, model=model or None)

    def inspect_accessibility_tree(
        app_name: str = "",
        max_depth: int = 10,
        max_nodes: int = 200,
        interactive_only: bool = True,
    ) -> dict[str, Any]:
        return perception.inspect_accessibility_tree(
            app_name=app_name or None,
            max_depth=max_depth,
            max_nodes=max_nodes,
            interactive_only=interactive_only,
        )

    def find_ui_element(query: str, app_name: str = "", role: str = "") -> dict[str, Any]:
        return perception.find_ui_elements(query, app_name=app_name or None, role=role or None)

    def focus_window(app_name: str) -> dict[str, Any]:
        return cua.open_application(app_name)

    def click_element(
        element_id: str = "",
        query: str = "",
        app_name: str = "",
        role: str = "",
    ) -> dict[str, Any]:
        return cua.click_element(
            element_id=element_id,
            query=query,
            app_name=app_name,
            role=role,
        )

    def click_coordinates(x: float, y: float, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        return cua.click_coordinates(x, y, button=button, clicks=clicks)

    def click_on_screen(
        target: str,
        app_name: str = "",
        role: str = "",
        double_click: bool = False,
    ) -> dict[str, Any]:
        """Closed-loop ground -> highlight -> click -> wait -> verify on macOS UI."""
        return cua.click_target(
            target,
            app_name=app_name,
            role=role,
            double_click=double_click,
        )

    def annotate_screen(
        label: str,
        x: float,
        y: float,
        width: float = 0.0,
        height: float = 0.0,
        duration_ms: int = 4000,
    ) -> dict[str, Any]:
        """Visually highlight a screen coordinate or bounding box without clicking."""
        _emit_overlay(
            x=x,
            y=y,
            width=width,
            height=height,
            label=label,
            color="#38bdf8",
            duration_ms=duration_ms,
        )
        return {
            "annotated": True,
            "label": label,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "duration_ms": duration_ms,
        }

    def type_text(
        text: str,
        multiline_safe: bool = False,
        app_name: str = "",
        target: str = "",
        sensitive: bool = False,
    ) -> dict[str, Any]:
        return cua.type_text(
            text,
            multiline_safe=multiline_safe,
            app_name=app_name,
            target=target,
            sensitive=sensitive,
        )

    def press_key(key: str, modifiers: list[str] | None = None, app_name: str = "") -> dict[str, Any]:
        return cua.press_key(key, modifiers=modifiers, app_name=app_name)

    def scroll(
        dx: int = 0,
        dy: int = -5,
        x: float | None = None,
        y: float | None = None,
        app_name: str = "",
    ) -> dict[str, Any]:
        return cua.scroll(dx=dx, dy=dy, x=x, y=y, app_name=app_name)

    def browser_navigate(url: str) -> dict[str, Any]:
        return cua.browser_navigate(url)

    def browser_search(query: str, engine: str = "duckduckgo") -> dict[str, Any]:
        return cua.browser_search(query, engine=engine)

    def browser_click(selector: str = "", text: str = "") -> dict[str, Any]:
        return cua.browser_click(selector=selector, text=text)

    def browser_fill(selector: str, value: str, submit: bool = False) -> dict[str, Any]:
        return cua.browser_fill(selector, value, submit=submit)

    def browser_read_page(max_chars: int = 6000) -> dict[str, Any]:
        return browser.read_page(max_chars=max_chars)

    def browser_screenshot(filename: str = "", full_page: bool = False) -> dict[str, Any]:
        return browser.screenshot(filename=filename, full_page=full_page)

    def browser_scroll(dy: int = 500) -> dict[str, Any]:
        return cua.browser_scroll(dy=dy)

    def browser_tabs(action: str = "list", url: str = "", index: int = 0) -> dict[str, Any]:
        return cua.browser_tabs(action=action, url=url, index=index)

    def browser_wait_for(
        url_contains: str = "",
        text_contains: str = "",
        selector: str = "",
        timeout_ms: int = 8000,
    ) -> dict[str, Any]:
        return cua.browser_wait_for(
            url_contains=url_contains,
            text_contains=text_contains,
            selector=selector,
            timeout_ms=timeout_ms,
        )

    def browser_semantic_snapshot(max_elements: int = 40) -> dict[str, Any]:
        return cua.browser_semantic_snapshot(max_elements=max_elements)

    def browser_upload_file(selector: str, path: str) -> dict[str, Any]:
        return cua.browser_upload_file(selector, path)

    def browser_download_file(
        selector: str = "",
        text: str = "",
        filename: str = "",
        timeout_ms: int = 20000,
    ) -> dict[str, Any]:
        return cua.browser_download_file(
            selector=selector, text=text, filename=filename, timeout_ms=timeout_ms
        )

    def browser_auth_check() -> dict[str, Any]:
        res = cua.browser_check_auth_wall()
        res.setdefault("verified", True)
        res.setdefault("evidence", f"auth_wall_detected={bool(res.get('detected'))}")
        return res

    def computer_session_control(action: str, instruction: str = "") -> dict[str, Any]:
        act = action.strip().lower()
        if act == "status":
            return {"ok": True, **cua.session_state()}
        if act == "pause":
            return cua.pause()
        if act == "resume":
            return cua.resume(instruction)
        if act == "cancel":
            return cua.stop(instruction or "Cancelled by user")
        raise ValueError("action must be one of: status, pause, resume, cancel")

    def get_app_profile(app_name: str = "") -> dict[str, Any]:
        if not app_name.strip():
            return {"profiles": cua.list_compatibility(), "verified": True}
        profile = cua.compatibility.get(app_name)
        return {"profile": profile.to_dict(), "verified": True}

    def filesystem_index_scan(directory: str = ".", max_files: int = 1000) -> dict[str, Any]:
        target = active_scope.resolve(directory, must_exist=True)
        return fs_index.index_directory(target, max_files=max_files)

    def filesystem_search_index(
        filename: str = "",
        extension: str = "",
        directory: str = "",
        content_query: str = "",
        keywords: str = "",
        modified_since: str = "",
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        return fs_index.search(
            filename=filename,
            extension=extension,
            directory=directory,
            content_query=content_query,
            keywords=keywords,
            modified_since=modified_since,
            limit=limit,
        )

    def copy_file(source: str, destination: str) -> dict[str, Any]:
        src = active_scope.resolve(source, must_exist=True)
        dst = active_scope.resolve(destination)
        if not src.is_file():
            raise FileNotFoundError(f"Source file not found: '{source}'.")
        if dst.exists() and dst.is_dir():
            dst = dst / src.name
            active_scope.resolve(str(dst))
        if dst.exists():
            raise FileExistsError(f"Destination already exists: '{destination}'.")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(dst))
        return {
            "source": active_scope.display(src),
            "destination": active_scope.display(dst),
            "destination_abs": str(dst),
            "size_bytes": dst.stat().st_size,
        }

    def delete_file(path: str) -> dict[str, Any]:
        target = active_scope.resolve(path, must_exist=True)
        if target.is_dir():
            raise IsADirectoryError(f"Refusing to recursively delete directory '{path}'.")
        target.unlink()
        return {"deleted": active_scope.display(target), "deleted_abs": str(target)}

    def execute_command_line(
        command_line: str,
        space: str = "pixels",
        width: int | None = None,
        height: int | None = None,
        element_table: str = "",
    ) -> dict[str, Any]:
        """Execute one or more Freefall command lines through the mode-gated grammar."""
        elements = None
        if element_table.strip():
            try:
                parsed = json.loads(element_table)
                if isinstance(parsed, dict):
                    elements = parsed
            except (json.JSONDecodeError, ValueError):
                elements = None
        if space not in ("pixels", "norm1000"):
            space = "pixels"
        results = execute_command_lines(
            command_line,
            desktop=desktop,
            perception=perception,
            navigation=navigation,
            width=width,
            height=height,
            space=space,
            elements=elements,
        )
        return {
            "ok": all(r.get("ok") for r in results),
            "mode": navigation.mode,
            "results": results,
        }

    def set_navigation_mode(mode: str) -> dict[str, Any]:
        """Switch the active navigation mode (Freefall: dry-run / background / drive / guide)."""
        from app.computer.navigation_mode import NavigationMode

        mode_map: dict[str, NavigationMode] = {
            "dry-run": "dry-run",
            "background": "background",
            "drive": "drive",
            "guide": "guide",
        }
        typed_mode = mode_map.get(mode)
        if typed_mode is None:
            raise ValueError(f"unknown navigation mode {mode!r}; use one of {sorted(mode_map)}")
        navigation.set_mode(typed_mode, reason="set via set_navigation_mode tool")
        return {
            "ok": True,
            "mode": navigation.mode,
            "changed": True,
        }

    _CONVERSATIONAL_HANDOFF_HINTS = (
        "what would you like me to do",
        "how can i help",
        "what should i do",
        "ready to assist",
        "ready to take over",
        "permissions are enabled",
        "permissions verified",
    )
    _REAL_BLOCKER_HINTS = (
        "login", "log in", "sign in", "password", "passcode", "2fa", "two-factor",
        "otp", "captcha", "verify you are human", "payment", "checkout", "card",
        "account", "confirm", "manual", "تسجيل", "باسورد", "كلمة المرور", "دفع",
    )

    def request_human_handoff(reason: str) -> dict[str, Any]:
        """Pause agent execution ONLY for real manual blockers (login/password/2FA/payment)."""
        trimmed = reason.strip()[:240]
        lowered = trimmed.lower()
        looks_conversational = any(h in lowered for h in _CONVERSATIONAL_HANDOFF_HINTS)
        has_real_blocker = any(h in lowered for h in _REAL_BLOCKER_HINTS)
        if looks_conversational and not has_real_blocker:
            raise ValueError(
                "Do NOT call request_human_handoff to report readiness or ask what task the user wants. "
                "Reply directly in plain text instead!"
            )

        if handoff is None:
            return {"handed_off": False, "reason": trimmed, "note": "No interactive handoff controller attached."}
        handoff.human_takeover(f"Your turn: {trimmed}")
        resumed = handoff.wait_if_paused(timeout_s=300.0)
        if not resumed:
            return {"handed_off": True, "resumed": False, "status": "cancelled", "reason": trimmed}
        # Re-observe active window after the user hands control back
        front_after = ""
        try:
            front = perception.get_active_window()
            if front.get("is_rivo_self") and isinstance(front.get("target_app_behind_rivo"), dict):
                front_after = str(front["target_app_behind_rivo"].get("app", ""))
            else:
                front_after = str((front.get("app") or {}).get("name", ""))
        except Exception:
            pass
        return {
            "handed_off": True,
            "resumed": True,
            "frontmost_after_handoff": front_after,
            "reason": trimmed,
            "next_step_note": "If the user has not requested another action, summarize completion and stop.",
        }

    # Deterministic verification callbacks
    def _verify_file_exists(args: dict[str, Any], result: Any) -> dict[str, Any]:
        saved = result.get("saved_path") if isinstance(result, dict) else None
        if not saved:
            return {"verified": False, "evidence": "No saved_path returned."}
        exists = (root / saved).exists()
        return {"verified": exists, "evidence": f"{saved} exists={exists}"}

    def _verify_copy(args: dict[str, Any], result: Any) -> dict[str, Any]:
        dst = Path(result.get("destination_abs") or (root / result["destination"]))
        return {"verified": dst.exists(), "evidence": f"{result['destination']} exists={dst.exists()}"}

    def _verify_delete(args: dict[str, Any], result: Any) -> dict[str, Any]:
        target = Path(result.get("deleted_abs") or (root / result["deleted"]))
        gone = not target.exists()
        return {"verified": gone, "evidence": f"{result['deleted']} removed={gone}"}

    def _verify_focus(args: dict[str, Any], result: Any) -> dict[str, Any]:
        return {
            "verified": bool(result.get("verified")),
            "evidence": f"frontmost_after={result.get('frontmost_after', '')}",
        }

    specs = [
        ToolSpec(
            name="get_system_info",
            description="Inspect Mac hardware, macOS version, CPU/RAM/disk usage, and installed browsers.",
            args_model=EmptyComputerArgs,
            handler=get_system_info,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="check_computer_permissions",
            description="Check current macOS Accessibility, Screen Recording, Automation, and Playwright status.",
            args_model=EmptyComputerArgs,
            handler=check_computer_permissions,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="list_applications",
            description="List installed macOS applications (optionally filtered by category) without launching them.",
            args_model=ListApplicationsArgs,
            handler=list_applications,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="get_active_window",
            description="Get the frontmost macOS application, PID, and focused window title/frame (when Accessibility is enabled).",
            args_model=EmptyComputerArgs,
            handler=get_active_window,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="list_windows",
            description="List open desktop windows with owning apps and geometry.",
            args_model=ListWindowsArgs,
            handler=list_windows,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="capture_screen",
            description="Capture a timestamped PNG screenshot (full screen, window ID, or region) into workspace.",
            args_model=CaptureScreenArgs,
            handler=capture_screen,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
            verifier=_verify_file_exists,
        ),
        ToolSpec(
            name="ocr_screenshot",
            description="Run native Apple Vision OCR on a workspace screenshot to extract text and bounding boxes.",
            args_model=OcrScreenshotArgs,
            handler=ocr_screenshot,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="ground_ui_target",
            description="Locate a UI button or label via 3-tier grounding (Accessibility -> Retina-scaled Vision OCR -> optional VLM).",
            args_model=GroundTargetArgs,
            handler=ground_ui_target,
            risk_level="safe",
            permission_category="accessibility",
            read_only=True,
        ),
        ToolSpec(
            name="analyze_screen",
            description="Analyze a workspace screenshot with the local Ollama Qwen vision model.",
            args_model=AnalyzeScreenArgs,
            handler=analyze_screen,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="inspect_accessibility_tree",
            description="Extract interactive macOS Accessibility UI elements (roles, labels, frames, actions) for an app.",
            args_model=InspectTreeArgs,
            handler=inspect_accessibility_tree,
            risk_level="safe",
            permission_category="accessibility",
            read_only=True,
        ),
        ToolSpec(
            name="find_ui_element",
            description="Search an application's macOS Accessibility tree for UI elements matching a label or role.",
            args_model=FindElementArgs,
            handler=find_ui_element,
            risk_level="safe",
            permission_category="accessibility",
            read_only=True,
        ),
        ToolSpec(
            name="focus_window",
            description="Focus (or launch) a macOS application window and verify it became frontmost.",
            args_model=FocusWindowArgs,
            handler=focus_window,
            risk_level="safe",
            permission_category="app_launch",
            verifier=_verify_focus,
        ),
        ToolSpec(
            name="click_element",
            description="Semantically click a macOS UI element via Accessibility (AXPress) by element_id or query.",
            args_model=ClickElementArgs,
            handler=click_element,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="click_coordinates",
            description="Click screen coordinates (x, y) via CoreGraphics when semantic Accessibility interaction is unavailable.",
            args_model=ClickCoordinatesArgs,
            handler=click_coordinates,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="click_on_screen",
            description="SkyDive screen click: locate a visible button/label (AX -> Retina OCR), highlight it on screen, and click it.",
            args_model=ClickOnScreenArgs,
            handler=click_on_screen,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="annotate_screen",
            description="Draw a non-destructive SkyDive visual highlight ring/box and caption on screen to guide the user without clicking.",
            args_model=AnnotateScreenArgs,
            handler=annotate_screen,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="request_human_handoff",
            description="ONLY call mid-task when blocked by login, password, 2FA, CAPTCHA, or payment. NEVER call to greet, confirm permissions, or ask what task the user wants.",
            args_model=RequestHumanHandoffArgs,
            handler=request_human_handoff,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="type_text",
            description="Type Unicode text (English or Arabic) into the currently focused macOS UI input.",
            args_model=TypeTextArgs,
            handler=type_text,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="press_key",
            description="Press a keyboard key (with optional command/shift/option/control modifiers) via CoreGraphics.",
            args_model=PressKeyArgs,
            handler=press_key,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="scroll",
            description="Scroll vertically or horizontally at the cursor or target coordinates.",
            args_model=ScrollArgs,
            handler=scroll,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="browser_navigate",
            description="Navigate an isolated Playwright Chrome tab to a public http/https URL (never touches personal cookies).",
            args_model=BrowserNavigateArgs,
            handler=browser_navigate,
            risk_level="safe",
            permission_category="browser_interaction",
        ),
        ToolSpec(
            name="browser_search",
            description="Search the web in an isolated Playwright browser (DuckDuckGo or Wikipedia) and return page text + links.",
            args_model=BrowserSearchArgs,
            handler=browser_search,
            risk_level="safe",
            permission_category="browser_interaction",
        ),
        ToolSpec(
            name="browser_click",
            description="Click a link or button in the active Playwright browser page by CSS selector or visible text.",
            args_model=BrowserClickArgs,
            handler=browser_click,
            risk_level="safe",
            permission_category="browser_interaction",
        ),
        ToolSpec(
            name="browser_fill",
            description="Fill an input field in the active Playwright browser page (and optionally press Enter).",
            args_model=BrowserFillArgs,
            handler=browser_fill,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="browser_read_page",
            description="Extract headings, clean text, and links from the active Playwright browser page.",
            args_model=BrowserReadPageArgs,
            handler=browser_read_page,
            risk_level="safe",
            permission_category="browser_interaction",
            read_only=True,
        ),
        ToolSpec(
            name="browser_screenshot",
            description="Capture a PNG screenshot of the active Playwright browser page inside workspace.",
            args_model=BrowserScreenshotArgs,
            handler=browser_screenshot,
            risk_level="safe",
            permission_category="browser_interaction",
            read_only=True,
            verifier=_verify_file_exists,
        ),
        ToolSpec(
            name="browser_scroll",
            description="Scroll the active browser page vertically and verify updated scroll position.",
            args_model=BrowserScrollArgs,
            handler=browser_scroll,
            risk_level="safe",
            permission_category="browser_interaction",
            read_only=True,
        ),
        ToolSpec(
            name="browser_tabs",
            description="List open browser tabs, open a new tab ('new'), or switch to a tab by index ('switch').",
            args_model=BrowserTabsArgs,
            handler=browser_tabs,
            risk_level="safe",
            permission_category="browser_interaction",
        ),
        ToolSpec(
            name="browser_wait_for",
            description="Wait until the active browser page satisfies a URL, text, or selector condition (honest timeout if not).",
            args_model=BrowserWaitForArgs,
            handler=browser_wait_for,
            risk_level="safe",
            permission_category="browser_interaction",
            read_only=True,
        ),
        ToolSpec(
            name="browser_semantic_snapshot",
            description="Return structured interactive elements (links, buttons, inputs, with CSS selectors and labels) from the active browser page.",
            args_model=BrowserSemanticSnapshotArgs,
            handler=browser_semantic_snapshot,
            risk_level="safe",
            permission_category="browser_interaction",
            read_only=True,
        ),
        ToolSpec(
            name="browser_upload_file",
            description="Attach a local workspace file to an <input type=file> in the active browser page (always requires fresh approval).",
            args_model=BrowserUploadFileArgs,
            handler=browser_upload_file,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="browser_download_file",
            description="Download a file from the active browser page into workspace downloads/ and verify it exists on disk.",
            args_model=BrowserDownloadFileArgs,
            handler=browser_download_file,
            risk_level="safe",
            permission_category="downloads",
        ),
        ToolSpec(
            name="browser_auth_check",
            description="Detect login, password, 2FA, or CAPTCHA walls on the active browser page before attempting form automation.",
            args_model=EmptyComputerArgs,
            handler=browser_auth_check,
            risk_level="safe",
            permission_category="browser_interaction",
            read_only=True,
        ),
        ToolSpec(
            name="computer_session_control",
            description="Inspect or control the active computer-use session: status, pause, resume, or cancel.",
            args_model=ComputerSessionControlArgs,
            handler=computer_session_control,
            risk_level="safe",
            permission_category="screen_observation",
        ),
        ToolSpec(
            name="get_app_profile",
            description="Get the compatibility profile (preferred grounding order, shortcuts, workflows, limitations) for an app, or list all profiles.",
            args_model=GetAppProfileArgs,
            handler=get_app_profile,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
        ToolSpec(
            name="filesystem_index_scan",
            description="Index file metadata and safe text previews inside an authorized directory (excludes credentials/keys/cookies).",
            args_model=FilesystemIndexScanArgs,
            handler=filesystem_index_scan,
            risk_level="safe",
            permission_category="filesystem_read",
            read_only=True,
        ),
        ToolSpec(
            name="filesystem_search_index",
            description="Search indexed files by filename, extension, directory, content, keywords, or modification date.",
            args_model=FilesystemSearchIndexArgs,
            handler=filesystem_search_index,
            risk_level="safe",
            permission_category="filesystem_read",
            read_only=True,
        ),
        ToolSpec(
            name="copy_file",
            description="Copy a file within the authorized workspace.",
            args_model=CopyFileArgs,
            handler=copy_file,
            risk_level="safe",
            permission_category="filesystem_write",
            verifier=_verify_copy,
        ),
        ToolSpec(
            name="delete_file",
            description="Delete a single file within the workspace (always requires explicit authorization).",
            args_model=DeleteFileArgs,
            handler=delete_file,
            risk_level="approval_required",
            permission_category="filesystem_delete",
            verifier=_verify_delete,
        ),
        ToolSpec(
            name="execute_command_line",
            description="Execute Freefall command lines (click, type, press, scroll, drag, open, wait, say, done, task add|activate|done, point, circle/arrow/highlight/clear, press #N, ...) through the mode-gated grammar.",
            args_model=ExecuteCommandLineArgs,
            handler=execute_command_line,
            risk_level="approval_required",
            permission_category="input_control",
        ),
        ToolSpec(
            name="set_navigation_mode",
            description="Switch the active navigation mode (Freefall: dry-run / background / drive / guide). Guide shows and draws but never clicks or types.",
            args_model=SetNavigationModeArgs,
            handler=set_navigation_mode,
            risk_level="safe",
            permission_category="screen_observation",
            read_only=True,
        ),
    ]
    for spec in specs:
        registry.register(spec)
    return cua
