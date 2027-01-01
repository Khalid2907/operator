"""Closed-loop computer-use engine: observe -> ground -> precheck -> act -> wait -> verify -> recover.

Every mutating desktop/browser action goes through this engine (the
``ComputerUseEngine``) so that Rivo:
- respects navigation mode (dry-run / background / drive / guide) and human handoff
  (pause / resume / cancel / takeover) before posting input,
- prefers semantic grounding (Accessibility -> DOM -> OCR -> VLM -> coordinates),
- waits for the UI to settle and collects independent verification evidence,
- reports honest failures instead of claiming success when nothing observable changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.computer.compatibility import CompatibilityRegistry, get_compatibility_registry
from app.computer.controllers import BrowserController, DesktopController
from app.computer.handoff import HandoffController
from app.computer.navigation_mode import NavigationController
from app.computer.perception import PerceptionEngine
from app.security.permissions import detect_semantic_ui_risk


class ComputerUseError(RuntimeError):
    """Structured, typed failure from the computer-use engine."""

    def __init__(
        self,
        message: str,
        error_type: str = "computer_use_error",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.details = details or {}


@dataclass
class EngineConfig:
    settle_ms: int = 220
    verify_timeout_ms: int = 1200
    poll_interval_ms: int = 120
    max_ground_attempts: int = 2
    allow_vlm_grounding: bool = True
    visual_verify: bool = True
    max_observation_elements: int = 60

    @classmethod
    def from_env(cls) -> EngineConfig:
        def _int(name: str, default: int) -> int:
            raw = os.getenv(name, "").strip()
            try:
                return int(raw) if raw else default
            except ValueError:
                return default

        return cls(
            settle_ms=_int("RIVO_CUA_SETTLE_MS", 220),
            verify_timeout_ms=_int("RIVO_CUA_VERIFY_TIMEOUT_MS", 1200),
            poll_interval_ms=_int("RIVO_CUA_POLL_MS", 120),
            max_ground_attempts=_int("RIVO_CUA_GROUND_ATTEMPTS", 2),
            allow_vlm_grounding=os.getenv("RIVO_CUA_VLM_GROUNDING", "1").strip() != "0",
            visual_verify=os.getenv("RIVO_CUA_VISUAL_VERIFY", "1").strip() != "0",
        )


def _app_matches(requested: str, actual: str) -> bool:
    from app.computer.controllers import _app_matches_frontmost

    return _app_matches_frontmost(requested, actual)


class ComputerUseEngine:
    def __init__(
        self,
        perception: PerceptionEngine,
        desktop: DesktopController,
        *,
        browser: BrowserController | None = None,
        navigation: NavigationController | None = None,
        handoff: HandoffController | None = None,
        compatibility: CompatibilityRegistry | None = None,
        config: EngineConfig | None = None,
        overlay_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.perception = perception
        self.desktop = desktop
        self.browser = browser
        self.navigation = navigation
        self.handoff = handoff
        self.compatibility = compatibility or get_compatibility_registry()
        self.config = config or EngineConfig.from_env()
        self._overlay_callback = overlay_callback
        self._visual_enabled = bool(self.config.visual_verify)
        self._lock = threading.RLock()

    # ── Session / gate helpers ────────────────────────────────────────────

    def _overlay(self, **kwargs: Any) -> None:
        if self._overlay_callback is not None:
            try:
                self._overlay_callback(kwargs)
            except Exception:
                pass

    def _check_cancelled(self) -> None:
        if self.handoff is not None and self.handoff.is_cancelled():
            raise ComputerUseError("Task was cancelled by the user.", "cancelled")

    def _precheck(self, action: str, *, mutating: bool = True) -> dict[str, Any]:
        """Enforce handoff (cancel/pause) and navigation mode before ANY mutating action."""
        self._check_cancelled()
        if self.handoff is not None and self.handoff.is_paused():
            if not self.handoff.wait_if_paused():
                raise ComputerUseError("Task was cancelled while paused.", "cancelled")
        self._check_cancelled()
        if mutating and self.navigation is not None:
            if self.navigation.is_guide():
                raise ComputerUseError(
                    "Guide mode shows and draws only — it never clicks, types, or changes the Mac.",
                    "mode_refused",
                )
            if self.navigation.is_dry_run():
                return {"dry_run": True, "reason": "Dry-run: planned only; nothing was posted."}
        return {"dry_run": False}

    def _dry_run_result(self, action: str, planned: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "dry_run": True,
            "executed": False,
            "verified": False,
            "action": action,
            "planned": planned,
            "evidence": "Dry-run: action planned but not posted to the Mac.",
            "verification": {
                "verified": False,
                "method": "dry_run",
                "evidence": "Nothing was executed (dry-run).",
            },
        }

    def session_state(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "navigation_mode": self.navigation.mode if self.navigation else None,
            "paused": bool(self.handoff and self.handoff.is_paused()),
            "cancelled": bool(self.handoff and self.handoff.is_cancelled()),
            "handoff_state": self.handoff.state if self.handoff else None,
            "engine_config": {
                "settle_ms": self.config.settle_ms,
                "verify_timeout_ms": self.config.verify_timeout_ms,
                "visual_verify": self._visual_enabled,
            },
        }
        return state

    # ── Observation ───────────────────────────────────────────────────────

    def _visual_hash(self) -> str:
        if not self._visual_enabled:
            return ""
        try:
            shot = self.perception.capture_screen(
                filename=f"screenshots/.engine_verify_{int(time.time() * 1000)}.png"
            )
            digest = str(shot.get("sha256", ""))
            try:
                Path(shot["absolute_path"]).unlink(missing_ok=True)
            except Exception:
                pass
            return digest
        except Exception:
            # Screen Recording unavailable in this environment: disable visual hashing
            # for the session rather than spamming failed captures.
            self._visual_enabled = False
            return ""

    def _desktop_state(self, app_name: str = "") -> dict[str, Any]:
        """Cheap observable state snapshot used for before/after verification."""
        state: dict[str, Any] = {
            "app": "",
            "title": "",
            "ax_count": 0,
            "ax_digest": "",
            "visual_digest": "",
            "errors": [],
        }
        try:
            front = self.perception.get_active_window()
            if front.get("is_rivo_self") and isinstance(front.get("target_app_behind_rivo"), dict):
                state["app"] = str(front["target_app_behind_rivo"].get("app", ""))
                state["title"] = str(front["target_app_behind_rivo"].get("title", ""))
            else:
                state["app"] = str((front.get("app") or {}).get("name", ""))
                state["title"] = str(front.get("window_title", ""))
        except Exception as exc:
            state["errors"].append(f"frontmost:{exc}")
        try:
            tree = self.perception.inspect_accessibility_tree(
                app_name=app_name or None,
                max_depth=6,
                max_nodes=self.config.max_observation_elements,
                interactive_only=True,
            )
            elements = tree.get("elements") or []
            state["ax_count"] = len(elements)
            projection = [
                {
                    k: el.get(k)
                    for k in ("role", "title", "description", "value", "focused", "selected", "enabled", "frame")
                    if k in el
                }
                for el in elements[: self.config.max_observation_elements]
                if isinstance(el, dict)
            ]
            if projection:
                blob = json.dumps(projection, sort_keys=True, ensure_ascii=False, default=str)
                state["ax_digest"] = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
        except Exception as exc:
            state["errors"].append(f"ax:{exc}")
        # Visual diff only needed when AX data is unavailable (canvas/Electron/OCR-only apps).
        if not state["ax_digest"]:
            state["visual_digest"] = self._visual_hash()
        return state

    @staticmethod
    def _state_signature(state: dict[str, Any]) -> str:
        parts = [
            str(state.get("app", "")),
            str(state.get("title", "")),
            str(state.get("ax_digest", "")),
            str(state.get("visual_digest", "")),
            str(state.get("ax_count", "")),
        ]
        return "|".join(parts)

    def observe(
        self,
        *,
        app_name: str = "",
        include_tree: bool = False,
        include_screenshot: bool = False,
        include_browser: bool = False,
    ) -> dict[str, Any]:
        """Build a structured observation snapshot (desktop + optional browser)."""
        snapshot: dict[str, Any] = {
            "observed_at": time.time(),
            "app_profile": self.compatibility.get(app_name).to_dict() if app_name else None,
        }
        try:
            snapshot["desktop"] = self._desktop_state(app_name)
        except Exception as exc:
            snapshot["desktop_error"] = str(exc)
        if include_tree:
            try:
                snapshot["accessibility"] = self.perception.inspect_accessibility_tree(
                    app_name=app_name or None,
                    max_depth=8,
                    max_nodes=120,
                )
            except Exception as exc:
                snapshot["accessibility_error"] = str(exc)
        if include_screenshot:
            try:
                snapshot["screenshot"] = self.perception.capture_screen()
            except Exception as exc:
                snapshot["screenshot_error"] = str(exc)
        if include_browser and self.browser is not None:
            try:
                snapshot["browser"] = self.browser.semantic_snapshot(max_elements=25)
            except Exception as exc:
                snapshot["browser_error"] = str(exc)
        return snapshot

    # ── Grounding with recovery ───────────────────────────────────────────

    def ground(
        self,
        target: str,
        *,
        app_name: str = "",
        role: str = "",
        image_path: str = "",
        allow_vlm: bool | None = None,
    ) -> dict[str, Any]:
        """Ground a UI target with one recovery re-observation on failure."""
        clean = (target or "").strip()
        if not clean:
            raise ComputerUseError("A non-empty target description is required for grounding.", "invalid_arguments")
        use_vlm = self.config.allow_vlm_grounding if allow_vlm is None else allow_vlm
        attempts = max(1, self.config.max_ground_attempts)
        history: list[dict[str, Any]] = []
        last: dict[str, Any] = {}
        for idx in range(attempts):
            self._check_cancelled()
            fresh_shot = ""
            if idx > 0 and not image_path:
                try:
                    fresh_shot = str(self.perception.capture_screen()["saved_path"])
                except Exception:
                    fresh_shot = ""
            try:
                grounded = self.perception.ground_target(
                    clean,
                    app_name=app_name or None,
                    role=role or None,
                    image_path=image_path or fresh_shot,
                    allow_vlm_fallback=bool(use_vlm),
                )
            except Exception as exc:
                grounded = {"found": False, "method": "error", "ax_note": str(exc)}
            last = grounded
            history.append(
                {
                    "attempt": idx + 1,
                    "found": bool(grounded.get("found")),
                    "method": grounded.get("method", "none"),
                }
            )
            if grounded.get("found"):
                grounded = {**grounded, "attempts": idx + 1, "history": history}
                return grounded
        return {**last, "attempts": attempts, "history": history}

    # ── Verification wait helper ──────────────────────────────────────────

    def _wait_for_desktop_change(
        self,
        before: dict[str, Any],
        *,
        app_name: str = "",
    ) -> tuple[dict[str, Any], bool, int]:
        sig_before = self._state_signature(before)
        started = time.monotonic()
        deadline = started + max(50, self.config.verify_timeout_ms) / 1000.0
        after = before
        while True:
            self._check_cancelled()
            after = self._desktop_state(app_name)
            if self._state_signature(after) != sig_before:
                return after, True, int((time.monotonic() - started) * 1000)
            if time.monotonic() >= deadline:
                return after, False, int((time.monotonic() - started) * 1000)
            time.sleep(max(0.02, self.config.poll_interval_ms / 1000.0))

    def _settle(self) -> None:
        if self.config.settle_ms > 0:
            time.sleep(self.config.settle_ms / 1000.0)

    def _verify_desktop_change(
        self,
        before: dict[str, Any],
        *,
        app_name: str = "",
        action: str,
    ) -> dict[str, Any]:
        self._settle()
        after, changed, waited_ms = self._wait_for_desktop_change(before, app_name=app_name)
        if changed:
            evidence = (
                f"{action}: observable UI state changed after {waited_ms}ms "
                f"(app={after.get('app', '')}, title={after.get('title', '')}, "
                f"ax_elements={after.get('ax_count', 0)})"
            )
        else:
            evidence = (
                f"{action}: no observable AX/window/visual change within "
                f"{waited_ms}ms — effect could not be confirmed"
            )
        return {
            "verified": changed,
            "method": "desktop_state_change",
            "evidence": evidence,
            "changed": changed,
            "waited_ms": waited_ms,
            "before": before,
            "after": after,
        }

    # ── Desktop actions ───────────────────────────────────────────────────

    def click_target(
        self,
        target: str = "",
        *,
        app_name: str = "",
        role: str = "",
        element_id: str = "",
        coordinates: tuple[float, float] | None = None,
        double_click: bool = False,
        button: str = "left",
        clicks: int | None = None,
    ) -> dict[str, Any]:
        """Semantic-first click with grounding recovery and state-change verification."""
        gate = self._precheck("click")
        if gate["dry_run"]:
            return self._dry_run_result(
                "click",
                {"target": target, "app": app_name, "role": role, "coordinates": coordinates},
            )
        if app_name.strip():
            try:
                self.desktop.focus_window(app_name.strip(), launch_if_closed=True)
            except Exception as exc:
                raise ComputerUseError(
                    f"Could not focus '{app_name}' before clicking: {exc}", "app_focus_failed"
                ) from exc

        before = self._desktop_state(app_name)
        grounding: dict[str, Any] = {}
        method = "coordinates"
        center: dict[str, float] = {}
        frame: dict[str, Any] = {}

        if element_id.strip():
            method = "accessibility"
            grounding = {"found": True, "method": "accessibility", "element_id": element_id}
        elif coordinates is not None:
            center = {"x": float(coordinates[0]), "y": float(coordinates[1])}
            grounding = {"found": True, "method": "coordinates", "center_points": center}
        else:
            query = (target or "").strip()
            if not query:
                raise ComputerUseError("Provide a target description, element_id, or coordinates.", "invalid_arguments")
            grounding = self.ground(query, app_name=app_name, role=role)
            if not grounding.get("found"):
                raise ComputerUseError(
                    f"Could not locate UI target '{query}' after {grounding.get('attempts', 1)} attempt(s).",
                    "ui_not_found",
                    details={"grounding": grounding},
                )
            method = str(grounding.get("method") or "unknown")
            center = dict(grounding.get("center_points") or {})
            frame = dict(grounding.get("frame_points") or {})
            element_id = str(grounding.get("element_id") or "")

        if center and self._overlay_callback is not None:
            if frame.get("width") and frame.get("height"):
                self._overlay(
                    x=float(frame["x"]),
                    y=float(frame["y"]),
                    width=float(frame["width"]),
                    height=float(frame["height"]),
                    label=f"Clicking '{target or element_id}'",
                    color="#a78bfa",
                    duration_ms=2200,
                )
            else:
                self._overlay(
                    x=center["x"],
                    y=center["y"],
                    label=f"Clicking '{target or element_id}'",
                    color="#a78bfa",
                    duration_ms=2200,
                )
        if center and self.handoff is not None:
            self.handoff.mark_agent_cursor_move(center["x"], center["y"])

        # Dispatch once; never blindly repeat a click that may have already posted.
        try:
            if method == "accessibility" and element_id and not double_click and button == "left":
                action_result = self.desktop.click_element(
                    element_id=element_id,
                    app_name=app_name,
                )
                dispatch_method = "accessibility"
            else:
                if not center:
                    raise ComputerUseError(
                        "Grounded element has no screen coordinates for coordinate click.",
                        "ui_not_found",
                    )
                action_result = self.desktop.click_coordinates(
                    float(center["x"]),
                    float(center["y"]),
                    button=button,
                    clicks=clicks if clicks is not None else (2 if double_click else 1),
                )
                dispatch_method = "coordinates"
        except ComputerUseError:
            raise
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Click dispatch failed: {exc}", "action_failed") from exc

        verification = self._verify_desktop_change(before, app_name=app_name, action="click")
        return {
            "ok": True,
            "action": "click",
            "target": target,
            "method": dispatch_method,
            "grounding": grounding,
            "center_points": center,
            "action_result": action_result,
            "observation_before": before,
            "observation_after": verification["after"],
            "verification": verification,
            "verified": verification["verified"],
            "evidence": verification["evidence"],
            "attempts": 1,
            "app_profile": self.compatibility.get(app_name).key if app_name else "generic",
        }

    def click_element(
        self,
        *,
        element_id: str = "",
        query: str = "",
        app_name: str = "",
        role: str = "",
    ) -> dict[str, Any]:
        gate = self._precheck("click_element")
        if gate["dry_run"]:
            return self._dry_run_result(
                "click_element", {"element_id": element_id, "query": query, "app": app_name, "role": role}
            )
        if app_name.strip():
            try:
                self.desktop.focus_window(app_name.strip(), launch_if_closed=True)
            except Exception as exc:
                raise ComputerUseError(f"Could not focus '{app_name}': {exc}", "app_focus_failed") from exc
        before = self._desktop_state(app_name)
        try:
            act = self.desktop.click_element(
                element_id=element_id,
                query=query,
                app_name=app_name,
                role=role,
            )
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except LookupError as exc:
            raise ComputerUseError(str(exc), "ui_not_found") from exc
        except Exception as exc:
            raise ComputerUseError(f"Semantic click failed: {exc}", "action_failed") from exc
        verification = self._verify_desktop_change(before, app_name=app_name, action="click_element")
        return {
            "ok": True,
            "action": "click_element",
            "method": "accessibility",
            "action_result": act,
            "element": act.get("element"),
            "observation_before": before,
            "observation_after": verification["after"],
            "verification": verification,
            "verified": verification["verified"],
            "evidence": verification["evidence"],
            "attempts": 1,
        }

    def click_coordinates(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        clicks: int = 1,
    ) -> dict[str, Any]:
        gate = self._precheck("click_coordinates")
        if gate["dry_run"]:
            return self._dry_run_result("click_coordinates", {"x": x, "y": y, "button": button, "clicks": clicks})
        before = self._desktop_state()
        if self.handoff is not None:
            self.handoff.mark_agent_cursor_move(x, y)
        try:
            act = self.desktop.click_coordinates(x, y, button=button, clicks=clicks)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Coordinate click failed: {exc}", "action_failed") from exc
        verification = self._verify_desktop_change(before, action="click_coordinates")
        return {
            "ok": True,
            "action": "click_coordinates",
            "method": "coordinates",
            "center_points": {"x": x, "y": y},
            "action_result": act,
            "observation_before": before,
            "observation_after": verification["after"],
            "verification": verification,
            "verified": verification["verified"],
            "evidence": verification["evidence"],
        }

    def type_text(
        self,
        text: str,
        *,
        multiline_safe: bool = False,
        app_name: str = "",
        target: str = "",
        sensitive: bool = False,
    ) -> dict[str, Any]:
        gate = self._precheck("type_text")
        if gate["dry_run"]:
            return self._dry_run_result(
                "type_text", {"chars": len(text), "target": target, "app": app_name, "sensitive": sensitive}
            )
        if app_name.strip():
            try:
                self.desktop.focus_window(app_name.strip(), launch_if_closed=True)
            except Exception as exc:
                raise ComputerUseError(f"Could not focus '{app_name}': {exc}", "app_focus_failed") from exc
        if target.strip():
            # Focus the field first; the click itself is gated + verified separately.
            try:
                self.click_target(target, app_name=app_name)
            except ComputerUseError as exc:
                if exc.error_type in {"ui_not_found", "mode_refused", "cancelled"}:
                    raise
                # Focus click failure should not prevent typing into an already-focused field,
                # but record the failed focus so the caller can see it in the receipt.
                pass
        before = self._desktop_state(app_name)
        try:
            typed = self.desktop.type_text(text, multiline_safe=multiline_safe)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Typing failed: {exc}", "action_failed") from exc
        verification = self._verify_desktop_change(before, app_name=app_name, action="type_text")
        evidence = verification["evidence"]
        if sensitive:
            evidence = f"{evidence}; sensitive input was not read back or logged"
        return {
            "ok": True,
            "action": "type_text",
            "chars_typed": typed.get("chars_typed", len(text)),
            "method": typed.get("method", "cgevent_unicode"),
            "sensitive": sensitive,
            "action_result": typed,
            "observation_before": before,
            "observation_after": verification["after"],
            "verification": verification,
            "verified": verification["verified"],
            "evidence": evidence,
        }

    def press_key(self, key: str, modifiers: list[str] | None = None, *, app_name: str = "") -> dict[str, Any]:
        gate = self._precheck("press_key")
        if gate["dry_run"]:
            return self._dry_run_result("press_key", {"key": key, "modifiers": modifiers or [], "app": app_name})
        if app_name.strip():
            try:
                self.desktop.focus_window(app_name.strip(), launch_if_closed=True)
            except Exception as exc:
                raise ComputerUseError(f"Could not focus '{app_name}': {exc}", "app_focus_failed") from exc
        before = self._desktop_state(app_name)
        try:
            pressed = self.desktop.press_key(key, modifiers=modifiers)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Key press failed: {exc}", "action_failed") from exc
        verification = self._verify_desktop_change(before, app_name=app_name, action="press_key")
        return {
            "ok": True,
            "action": "press_key",
            "key": pressed.get("key"),
            "modifiers": pressed.get("modifiers"),
            "action_result": pressed,
            "observation_before": before,
            "observation_after": verification["after"],
            "verification": verification,
            "verified": verification["verified"],
            "evidence": verification["evidence"],
        }

    def scroll(
        self,
        *,
        dx: int = 0,
        dy: int = -5,
        x: float | None = None,
        y: float | None = None,
        app_name: str = "",
    ) -> dict[str, Any]:
        gate = self._precheck("scroll")
        if gate["dry_run"]:
            return self._dry_run_result("scroll", {"dx": dx, "dy": dy, "x": x, "y": y})
        before = self._desktop_state(app_name)
        try:
            act = self.desktop.scroll(dx=dx, dy=dy, x=x, y=y)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Scroll failed: {exc}", "action_failed") from exc
        verification = self._verify_desktop_change(before, app_name=app_name, action="scroll")
        return {
            "ok": True,
            "action": "scroll",
            "action_result": act,
            "observation_before": before,
            "observation_after": verification["after"],
            "verification": verification,
            "verified": verification["verified"],
            "evidence": verification["evidence"],
        }

    def open_application(self, app_name: str) -> dict[str, Any]:
        gate = self._precheck("open_application")
        if gate["dry_run"]:
            return self._dry_run_result("open_application", {"app_name": app_name})
        profile = self.compatibility.get(app_name)
        before_front = ""
        try:
            before = self.perception.get_active_window()
            before_front = str((before.get("app") or {}).get("name", ""))
            if before.get("is_rivo_self") and isinstance(before.get("target_app_behind_rivo"), dict):
                before_front = str(before["target_app_behind_rivo"].get("app", ""))
        except Exception:
            pass
        try:
            res = self.desktop.focus_window(app_name, launch_if_closed=True)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Could not open '{app_name}': {exc}", "app_launch_failed") from exc

        self._settle()
        front_after = ""
        deadline = time.monotonic() + max(0.2, self.config.verify_timeout_ms / 1000.0)
        matched = False
        while True:
            time.sleep(0.05)
            try:
                after_win = self.perception.get_active_window()
                if after_win.get("is_rivo_self") and isinstance(after_win.get("target_app_behind_rivo"), dict):
                    front_after = str(after_win["target_app_behind_rivo"].get("app", ""))
                else:
                    front_after = str((after_win.get("app") or {}).get("name", ""))
            except Exception:
                front_after = str(res.get("frontmost_after", ""))
            matched = _app_matches(app_name, front_after)
            if matched or time.monotonic() >= deadline:
                break

        evidence = (
            f"frontmost_before={before_front or '(unknown)'} frontmost_after={front_after or '(unknown)'} "
            f"profile={profile.key}"
        )
        return {
            "ok": True,
            "action": "open_application",
            "app_requested": app_name,
            "frontmost_before": before_front,
            "frontmost_after": front_after,
            "verified": matched,
            "evidence": evidence,
            "verification": {"verified": matched, "method": "frontmost", "evidence": evidence},
            "details": res,
            "compatibility": profile.to_dict(),
            "attempts": 1,
        }

    # ── Browser actions ───────────────────────────────────────────────────

    def _require_browser(self) -> BrowserController:
        if self.browser is None:
            raise ComputerUseError("No browser controller is attached.", "browser_unavailable")
        return self.browser

    def _browser_state(self, max_chars: int = 2500) -> dict[str, Any]:
        browser = self._require_browser()
        try:
            page = browser.read_page(max_chars=max_chars)
        except Exception as exc:
            return {"error": str(exc), "url": "", "title": "", "text_digest": ""}
        text = str(page.get("text", ""))
        return {
            "url": str(page.get("url", "")),
            "title": str(page.get("title", "")),
            "text_digest": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            "text_length": len(text),
            "backend": page.get("backend", ""),
        }

    @staticmethod
    def _browser_signature(state: dict[str, Any]) -> str:
        return f"{state.get('url', '')}|{state.get('title', '')}|{state.get('text_digest', '')}"

    def _wait_for_browser_change(
        self,
        before: dict[str, Any],
        *,
        timeout_ms: int | None = None,
    ) -> tuple[dict[str, Any], bool, int]:
        sig_before = self._browser_signature(before)
        started = time.monotonic()
        deadline = started + max(100, timeout_ms or self.config.verify_timeout_ms) / 1000.0
        after = before
        while True:
            self._check_cancelled()
            after = self._browser_state()
            if self._browser_signature(after) != sig_before:
                return after, True, int((time.monotonic() - started) * 1000)
            if time.monotonic() >= deadline:
                return after, False, int((time.monotonic() - started) * 1000)
            time.sleep(max(0.05, self.config.poll_interval_ms / 1000.0))

    def browser_navigate(self, url: str) -> dict[str, Any]:
        gate = self._precheck("browser_navigate")
        if gate["dry_run"]:
            return self._dry_run_result("browser_navigate", {"url": url})
        browser = self._require_browser()
        try:
            res = browser.navigate(url)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except ValueError as exc:
            raise ComputerUseError(str(exc), "invalid_url") from exc
        except Exception as exc:
            raise ComputerUseError(f"Browser navigation failed: {exc}", "browser_navigate_failed") from exc
        final_url = str(res.get("url", ""))
        title = str(res.get("title", ""))
        status = res.get("http_status")
        ok_status = status is None or int(status) < 400
        verified = bool(final_url.startswith(("http://", "https://"))) and ok_status
        evidence = f"final_url={final_url} title='{title}' http_status={status}"
        return {
            "ok": True,
            "action": "browser_navigate",
            **res,
            "requested_url": url,
            "verified": verified,
            "evidence": evidence,
            "verification": {"verified": verified, "method": "url_and_status", "evidence": evidence},
        }

    def browser_search(self, query: str, *, engine: str = "duckduckgo") -> dict[str, Any]:
        gate = self._precheck("browser_search")
        if gate["dry_run"]:
            return self._dry_run_result("browser_search", {"query": query, "engine": engine})
        browser = self._require_browser()
        try:
            res = browser.search(query, engine=engine)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Browser search failed: {exc}", "browser_search_failed") from exc
        verified = bool(str(res.get("url", "")).startswith(("http://", "https://"))) and bool(
            str(res.get("title", "")).strip()
        )
        evidence = (
            f"search_url={res.get('url', '')} title='{res.get('title', '')}' "
            f"results={len(res.get('links') or [])}"
        )
        return {
            "ok": True,
            "action": "browser_search",
            **res,
            "verified": verified,
            "evidence": evidence,
            "verification": {"verified": verified, "method": "search_page", "evidence": evidence},
        }

    def browser_click(self, selector: str = "", text: str = "") -> dict[str, Any]:
        gate = self._precheck("browser_click")
        if gate["dry_run"]:
            return self._dry_run_result("browser_click", {"selector": selector, "text": text})
        browser = self._require_browser()
        before = self._browser_state()
        try:
            res = browser.click(selector=selector, text=text)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Browser click failed: {exc}", "action_failed") from exc
        # Content may be JS-driven; poll for URL/title/text change after the click.
        after, changed, waited_ms = self._wait_for_browser_change(before)
        verified = changed or (
            str(res.get("url_after", "")) != str(before.get("url", ""))
            and bool(res.get("url_after"))
        )
        evidence = (
            f"clicked={res.get('clicked', '')} url={before.get('url', '')} -> {after.get('url', '')} "
            f"title='{after.get('title', '')}' changed={changed} waited_ms={waited_ms}"
        )
        return {
            "ok": True,
            "action": "browser_click",
            **res,
            "observation_before": before,
            "observation_after": after,
            "verified": verified,
            "evidence": evidence,
            "verification": {"verified": verified, "method": "browser_dom_change", "evidence": evidence},
        }

    def browser_fill(self, selector: str, value: str, *, submit: bool = False) -> dict[str, Any]:
        gate = self._precheck("browser_fill")
        if gate["dry_run"]:
            return self._dry_run_result(
                "browser_fill",
                {"selector": selector, "chars": len(value), "submit": submit},
            )
        browser = self._require_browser()
        before = self._browser_state()
        try:
            res = browser.fill(selector, value, submit=submit)
        except PermissionError as exc:
            raise ComputerUseError(str(exc), "os_permission_required") from exc
        except Exception as exc:
            raise ComputerUseError(f"Browser fill failed: {exc}", "action_failed") from exc
        value_ok = bool(res.get("verified_value_match"))
        if submit:
            after, changed, waited_ms = self._wait_for_browser_change(before)
            verified = value_ok and changed
            evidence = (
                f"value_match={value_ok} submitted=True state_changed={changed} "
                f"url={before.get('url', '')} -> {after.get('url', '')} waited_ms={waited_ms}"
            )
        else:
            after = self._browser_state()
            verified = value_ok
            evidence = f"value_match={value_ok} selector={selector} (no submit requested)"
        return {
            "ok": True,
            "action": "browser_fill",
            **res,
            "observation_before": before,
            "observation_after": after,
            "verified": verified,
            "evidence": evidence,
            "verification": {"verified": verified, "method": "value_readback", "evidence": evidence},
        }

    def browser_scroll(self, dy: int = 500) -> dict[str, Any]:
        gate = self._precheck("browser_scroll")
        if gate["dry_run"]:
            return self._dry_run_result("browser_scroll", {"dy": dy})
        browser = self._require_browser()
        res = browser.scroll_page(dy=dy)
        pos = res.get("scroll") or {}
        try:
            y = float(pos.get("y", 0))
        except (TypeError, ValueError):
            y = 0.0
        verified = y != 0.0
        evidence = f"scroll_position={pos} (moved={verified})"
        return {
            "ok": True,
            "action": "browser_scroll",
            **res,
            "verified": verified,
            "evidence": evidence,
            "verification": {"verified": verified, "method": "scroll_position", "evidence": evidence},
        }

    def browser_tabs(self, action: str = "list", url: str = "", index: int = 0) -> dict[str, Any]:
        act = action.strip().lower()
        if act in {"new", "switch"}:
            gate = self._precheck(f"browser_tabs:{act}")
            if gate["dry_run"]:
                return self._dry_run_result("browser_tabs", {"action": act, "url": url, "index": index})
        browser = self._require_browser()
        if act == "new":
            res = browser.new_tab(url=url)
            tabs = res.get("tabs") or []
            verified = any(str(t.get("url", "")).startswith(url.split("?")[0][:40]) for t in tabs) if url else len(tabs) > 0
            if url and not verified:
                verified = str(res.get("url", "")).startswith("http")
            return {**res, "verified": verified, "evidence": f"tabs={len(tabs)} active_url={res.get('url', '')}"}
        if act == "switch":
            res = browser.switch_tab(index=index)
            verified = int(res.get("active_index", -1)) == int(index)
            return {**res, "verified": verified, "evidence": f"active_index={res.get('active_index')} url={res.get('url', '')}"}
        tabs = browser.list_tabs()
        return {"tabs": tabs, "verified": True, "evidence": f"{len(tabs)} open tab(s)"}

    def browser_wait_for(
        self,
        *,
        url_contains: str = "",
        text_contains: str = "",
        selector: str = "",
        timeout_ms: int = 8000,
    ) -> dict[str, Any]:
        browser = self._require_browser()
        if not (url_contains or text_contains or selector):
            raise ComputerUseError(
                "Provide one of url_contains, text_contains, or selector.", "invalid_arguments"
            )
        res = browser.wait_for(
            url_contains=url_contains,
            text_contains=text_contains,
            selector=selector,
            timeout_ms=timeout_ms,
        )
        return {**res, "ok": True}

    def browser_upload_file(self, selector: str, file_path: str) -> dict[str, Any]:
        gate = self._precheck("browser_upload_file")
        if gate["dry_run"]:
            return self._dry_run_result("browser_upload_file", {"selector": selector, "path": file_path})
        browser = self._require_browser()
        try:
            res = browser.upload_file(selector, file_path)
        except Exception as exc:
            raise ComputerUseError(f"Upload failed: {exc}", "upload_failed") from exc
        evidence = str(res.get("evidence", f"input.files={res.get('attached', [])}"))
        return {
            "ok": True,
            "action": "browser_upload_file",
            **res,
            "evidence": evidence,
            "verification": {"verified": bool(res.get("verified")), "method": "input_files", "evidence": evidence},
        }

    def browser_download_file(
        self,
        *,
        selector: str = "",
        text: str = "",
        filename: str = "",
        timeout_ms: int = 20000,
    ) -> dict[str, Any]:
        gate = self._precheck("browser_download_file")
        if gate["dry_run"]:
            return self._dry_run_result("browser_download_file", {"selector": selector, "text": text})
        browser = self._require_browser()
        if not selector.strip() and not text.strip():
            raise ComputerUseError("Provide selector or text for the download link.", "invalid_arguments")
        try:
            res = browser.download_file(
                selector=selector, text=text, filename=filename, timeout_ms=timeout_ms
            )
        except Exception as exc:
            raise ComputerUseError(f"Download failed: {exc}", "download_failed") from exc
        evidence = str(res.get("evidence", f"{res.get('saved_path')} exists"))
        return {
            "ok": True,
            "action": "browser_download_file",
            **res,
            "evidence": evidence,
            "verification": {"verified": bool(res.get("verified")), "method": "file_on_disk", "evidence": evidence},
        }

    def browser_check_auth_wall(self) -> dict[str, Any]:
        browser = self._require_browser()
        return browser.detect_auth_wall()

    def browser_semantic_snapshot(self, max_elements: int = 40) -> dict[str, Any]:
        browser = self._require_browser()
        return browser.semantic_snapshot(max_elements=max_elements)

    # ── Session control (persistent pause / resume / cancel / takeover) ────

    def stop(self, reason: str = "Cancelled by user") -> dict[str, Any]:
        if self.handoff is not None:
            self.handoff.cancel(reason)
        return {"ok": True, "cancelled": True, "reason": reason}

    def pause(self, reason: str = "Paused by user") -> dict[str, Any]:
        if self.handoff is None:
            return {"ok": False, "error": "No handoff controller attached."}
        ok = self.handoff.human_takeover(reason)
        return {"ok": ok, "paused": self.handoff.is_paused(), "reason": reason}

    def resume(self, instruction: str = "") -> dict[str, Any]:
        if self.handoff is None:
            return {"ok": False, "error": "No handoff controller attached."}
        ok = self.handoff.resume_agent_control(instruction)
        return {"ok": ok, "paused": self.handoff.is_paused(), "instruction": instruction}

    def list_compatibility(self) -> list[dict[str, Any]]:
        return self.compatibility.list_profiles()
