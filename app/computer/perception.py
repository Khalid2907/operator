import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.computer.native import NativeBackend, NativeBridge, NativeError
from app.llm.ollama_client import OllamaClient
from app.tools.filesystem import _resolve_safe_path

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


def _default_runner(cmd: list[str], *, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def _image_dimensions(path: Path, runner: CommandRunner = _default_runner) -> dict[str, int]:
    try:
        proc = runner(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)], timeout=5)
        if proc.returncode != 0:
            return {}
        w_m = re.search(r"pixelWidth:\s*(\d+)", proc.stdout)
        h_m = re.search(r"pixelHeight:\s*(\d+)", proc.stdout)
        out: dict[str, int] = {}
        if w_m:
            out["width_px"] = int(w_m.group(1))
        if h_m:
            out["height_px"] = int(h_m.group(1))
        return out
    except Exception:
        return {}


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class PerceptionEngine:
    """macOS computer perception: screenshots, AX tree, Vision OCR, VLM analysis, visual diffing.

    Never bypasses macOS privacy controls: checks Accessibility and Screen Recording status
    before attempting restricted calls and returns structured `permission_required` diagnostics.
    """

    def __init__(
        self,
        workspace_root: Path,
        *,
        native: NativeBackend | None = None,
        ollama_client: OllamaClient | None = None,
        runner: CommandRunner = _default_runner,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        self.native: NativeBackend = native or NativeBridge()
        self.ollama = ollama_client
        self._runner = runner
        self._perm_cache: tuple[float, dict[str, Any]] | None = None
        self._win_cache: tuple[float, bool, dict[str, Any]] | None = None

    def check_permissions(self, *, prompt: bool = False) -> dict[str, Any]:
        """Inspect current macOS TCC permissions and available perception backends."""
        now = time.monotonic()
        if not prompt and self._perm_cache is not None and (now - self._perm_cache[0]) < 1.5:
            return dict(self._perm_cache[1])
        status: dict[str, Any] = {
            "accessibility": False,
            "screen_recording": False,
            "automation_system_events": False,
            "playwright_installed": False,
            "display": {},
            "remediation": [],
        }
        try:
            native_status = self.native.call("status", {"prompt": prompt}, timeout=10)
            status["accessibility"] = bool(native_status.get("accessibility", False))
            status["screen_recording"] = bool(native_status.get("screen_recording", False))
            status["display"] = native_status.get("display", {})
            status["process"] = native_status.get("process", "")
        except NativeError as exc:
            status["native_error"] = str(exc)

        try:
            proc = self._runner(
                [
                    "osascript",
                    "-e",
                    'tell application "System Events" to get name of first application process whose frontmost is true',
                ],
                timeout=5,
            )
            status["automation_system_events"] = proc.returncode == 0
        except Exception:
            status["automation_system_events"] = False

        status["playwright_installed"] = importlib.util.find_spec("playwright") is not None

        remediation: list[str] = []
        if not status["accessibility"]:
            remediation.append(
                "Enable Accessibility in System Settings -> Privacy & Security -> Accessibility "
                "for Rivo.app (or the terminal/IDE launching Rivo) to inspect UI trees and send mouse/keyboard input."
            )
        if not status["screen_recording"]:
            remediation.append(
                "Enable Screen & System Audio Recording in System Settings -> Privacy & Security -> "
                "Screen & System Audio Recording to capture desktop screenshots and read CGWindow titles."
            )
        status["remediation"] = remediation
        if not prompt:
            self._perm_cache = (time.monotonic(), dict(status))
        return status

    def get_active_window(self) -> dict[str, Any]:
        """Return active app metadata plus focused window title/frame, flagging Rivo's own window."""
        info = self.native.call("frontmost", timeout=10)
        app = info.get("app") or {}
        app_name = str(app.get("name", ""))
        bundle_id = str(app.get("bundle_id", ""))
        pid = app.get("pid")
        win_title = str(info.get("window_title", ""))

        is_rivo_self = (
            bundle_id == "com.khalid.rivo"
            or app_name == "Rivo"
            or (pid is not None and int(pid) == os.getpid())
            or (app_name == "Python" and ("rivo" in win_title.lower() or not win_title))
        )
        if is_rivo_self:
            info["is_rivo_self"] = True
            info["note"] = (
                "Rivo's own UI/HUD window is currently focused. Do NOT focus Python/Rivo; "
                "use target_app_behind_rivo or the app requested by the user."
            )
            try:
                wins = self.list_windows(on_screen_only=True).get("windows", [])
                for w in wins:
                    owner = str(w.get("app", ""))
                    if owner and owner not in {"Rivo", "Python", "Window Server", "Control Center", "Dock"}:
                        info["target_app_behind_rivo"] = {
                            "app": owner,
                            "title": str(w.get("title", "")),
                        }
                        break
            except Exception:
                pass
        return info

    def list_windows(self, *, on_screen_only: bool = True) -> dict[str, Any]:
        """List desktop windows (bounds & owning apps always available; titles require Screen Recording)."""
        now = time.monotonic()
        if self._win_cache is not None and self._win_cache[1] == on_screen_only and (now - self._win_cache[0]) < 1.5:
            return dict(self._win_cache[2])
        res = self.native.call("windows", {"on_screen_only": on_screen_only}, timeout=10)
        self._win_cache = (now, on_screen_only, dict(res))
        return res

    @staticmethod
    def compare_screen_state(before_sha256: str, after_sha256: str) -> dict[str, Any]:
        """Compare two screenshot fingerprints to verify whether a UI action changed the screen."""
        changed = bool(before_sha256 and after_sha256 and before_sha256 != after_sha256)
        return {"changed": changed, "before_sha256": before_sha256, "after_sha256": after_sha256}

    def capture_screen(
        self,
        *,
        filename: str = "",
        window_id: int | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> dict[str, Any]:
        """Capture full screen, a specific window ID, or an (x, y, w, h) region inside workspace."""
        rel_name = filename.strip()
        if not rel_name:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:18]
            rel_name = f"screenshots/capture_{stamp}.png"
        if not rel_name.lower().endswith(".png"):
            rel_name = f"{rel_name}.png"

        target = _resolve_safe_path(rel_name, self.workspace_root)
        target.parent.mkdir(parents=True, exist_ok=True)

        cmd = ["screencapture", "-x"]
        mode = "full_screen"
        if window_id is not None:
            cmd.extend(["-l", str(int(window_id))])
            mode = "window"
        elif region is not None:
            x, y, w, h = region
            if w <= 0 or h <= 0:
                raise ValueError("Region width and height must be positive integers.")
            cmd.extend(["-R", f"{int(x)},{int(y)},{int(w)},{int(h)}"])
            mode = "region"
        cmd.append(str(target))

        proc = self._runner(cmd, timeout=15)
        if proc.returncode != 0 or not target.exists():
            stderr = (proc.stderr or proc.stdout or "").strip()
            hint = (
                " Screen Recording permission is required in System Settings -> "
                "Privacy & Security -> Screen & System Audio Recording."
            )
            raise PermissionError(
                f"screencapture failed ({stderr or 'no image created'}).{hint}"
            )

        dims = _image_dimensions(target, runner=self._runner)
        return {
            "saved_path": str(target.relative_to(self.workspace_root)),
            "absolute_path": str(target),
            "mode": mode,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "size_bytes": target.stat().st_size,
            "sha256": compute_file_sha256(target),
            **dims,
        }

    def inspect_accessibility_tree(
        self,
        *,
        app_name: str | None = None,
        max_depth: int = 10,
        max_nodes: int = 250,
        interactive_only: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "max_depth": max(1, min(max_depth, 25)),
            "max_nodes": max(10, min(max_nodes, 1000)),
            "interactive_only": interactive_only,
        }
        if app_name:
            params["app"] = app_name
        return self.native.call("tree", params, timeout=20)

    def find_ui_elements(
        self,
        query: str,
        *,
        app_name: str | None = None,
        role: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"query": query, "limit": max(1, min(limit, 50))}
        if app_name:
            params["app"] = app_name
        if role:
            params["role"] = role
        return self.native.call("find", params, timeout=20)

    def ocr_screenshot(
        self,
        image_path: str,
        *,
        languages: list[str] | None = None,
        fast: bool = True,
    ) -> dict[str, Any]:
        """Run native Apple Vision OCR on a workspace screenshot and return text + bounding boxes."""
        target = _resolve_safe_path(image_path, self.workspace_root)
        if not target.exists():
            raise FileNotFoundError(f"Screenshot not found: '{image_path}'.")
        started = time.perf_counter()
        result = self.native.call(
            "ocr",
            {
                "path": str(target),
                "languages": languages or ["en-US", "ar-SA"],
                "fast": fast,
            },
            timeout=30,
        )
        result["duration_ms"] = int((time.perf_counter() - started) * 1000)
        result["full_text"] = "\n".join(line.get("text", "") for line in result.get("lines", []))
        return result

    def analyze_image_with_vlm(
        self,
        image_path: str,
        prompt: str,
        *,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Interpret a workspace screenshot using the local Ollama multimodal model (qwen3.5)."""
        if self.ollama is None:
            raise RuntimeError("Ollama client is not configured for vision analysis.")
        target = _resolve_safe_path(image_path, self.workspace_root)
        if not target.exists():
            raise FileNotFoundError(f"Image not found: '{image_path}'.")

        img_b64 = base64.b64encode(target.read_bytes()).decode("ascii")
        client = (
            OllamaClient(
                model=model,
                base_url=self.ollama.base_url,
                timeout=self.ollama.timeout,
                keep_alive=self.ollama.keep_alive,
            )
            if model and model != self.ollama.model
            else self.ollama
        )
        started = time.perf_counter()
        from app.llm.profiles import get_profile

        v_profile = get_profile("vision")
        answer = client.chat(
            prompt,
            images=[img_b64],
            think=v_profile.think,
            options=v_profile.to_ollama_options(),
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return {
            "model": client.model,
            "image_path": str(target.relative_to(self.workspace_root)),
            "analysis": answer.strip(),
            "duration_ms": elapsed_ms,
        }

    def ground_target(
        self,
        query: str,
        *,
        app_name: str | None = None,
        role: str | None = None,
        image_path: str = "",
        allow_vlm_fallback: bool = False,
    ) -> dict[str, Any]:
        """Hybrid 3-tier UI grounding: AX tree -> Apple Vision OCR (Retina-scaled) -> VLM.

        Always prefers deterministic semantic AX coordinates before visual OCR or VLM.
        Converts Retina pixel boxes to logical macOS screen points using display scale.
        """
        clean_q = query.strip()
        if not clean_q:
            raise ValueError("query cannot be empty.")

        # Tier 1: Semantic macOS Accessibility tree (instant, exact)
        ax_error = ""
        try:
            found = self.find_ui_elements(clean_q, app_name=app_name, role=role, limit=5)
            matches = found.get("matches", [])
            if matches:
                top = matches[0]
                frame = top.get("frame") or {}
                cx = frame.get("x", 0) + frame.get("width", 0) / 2.0
                cy = frame.get("y", 0) + frame.get("height", 0) / 2.0
                candidates = []
                for m in matches[:5]:
                    mf = m.get("frame") or {}
                    candidates.append(
                        {
                            "element_id": m.get("id", ""),
                            "role": m.get("role", ""),
                            "label": m.get("title") or m.get("description") or m.get("value") or "",
                            "frame_points": mf,
                            "center_points": {
                                "x": round(float(mf.get("x", 0)) + float(mf.get("width", 0)) / 2.0, 1),
                                "y": round(float(mf.get("y", 0)) + float(mf.get("height", 0)) / 2.0, 1),
                            },
                        }
                    )
                return {
                    "found": True,
                    "method": "accessibility",
                    "element_id": top.get("id", ""),
                    "role": top.get("role", ""),
                    "label": top.get("title") or top.get("description") or top.get("value") or clean_q,
                    "center_points": {"x": round(cx, 1), "y": round(cy, 1)},
                    "frame_points": frame,
                    "actions": top.get("actions", []),
                    "candidates": candidates,
                    "ambiguous": len(matches) > 1,
                }
        except NativeError as exc:
            ax_error = str(exc)

        # Tier 2: Fast native Apple Vision OCR with Retina-to-point coordinate scaling
        scale = 2.0
        try:
            st = self.native.call("status", {"prompt": False}, timeout=5)
            scale = float((st.get("display") or {}).get("scale") or 2.0)
        except Exception:
            pass

        shot_path = image_path.strip()
        if not shot_path:
            shot = self.capture_screen()
            shot_path = str(shot["saved_path"])

        ocr = self.ocr_screenshot(shot_path, fast=True)
        q_lower = clean_q.lower()
        for line in ocr.get("lines", []):
            text = str(line.get("text", ""))
            if q_lower in text.lower():
                box = line.get("box_px") or {}
                cx_px = float(box.get("x", 0)) + float(box.get("width", 0)) / 2.0
                cy_px = float(box.get("y", 0)) + float(box.get("height", 0)) / 2.0
                return {
                    "found": True,
                    "method": "vision_ocr",
                    "matched_text": text,
                    "confidence": line.get("confidence", 0.0),
                    "image_path": shot_path,
                    "display_scale": scale,
                    "box_px": box,
                    "center_points": {
                        "x": round(cx_px / scale, 1),
                        "y": round(cy_px / scale, 1),
                    },
                    "ax_note": ax_error or "No AX match; grounded via Vision OCR.",
                }

        # Tier 3: Optional local Qwen VLM visual grounding fallback.
        # We ask for strict JSON on a 0-1000 grid and only accept coordinates that parse
        # cleanly and fall inside the screenshot; otherwise return an unlocated hint.
        if allow_vlm_fallback and self.ollama is not None:
            vlm = self.analyze_image_with_vlm(
                shot_path,
                "You are a precise visual UI grounder. Locate the target described inside "
                f"<target>{clean_q}</target> in this screenshot. "
                "Respond with ONLY minified JSON: "
                '{"found": true|false, "x": 0-1000, "y": 0-1000, "confidence": 0-1, "text": "matched label"} '
                "where x,y is the center of the element on a 1000x1000 grid over the full image.",
            )
            analysis = str(vlm.get("analysis") or "")
            parsed: dict[str, Any] | None = None
            match = re.search(r"\{[\s\S]*\}", analysis)
            if match:
                try:
                    raw = json.loads(match.group(0))
                    if isinstance(raw, dict):
                        parsed = raw
                except json.JSONDecodeError:
                    parsed = None
            if parsed and parsed.get("found") is not False:
                raw_x = parsed.get("x")
                raw_y = parsed.get("y")
                if raw_x is not None and raw_y is not None:
                    try:
                        gx = float(raw_x)
                        gy = float(raw_y)
                        if 0.0 <= gx <= 1000.0 and 0.0 <= gy <= 1000.0:
                            try:
                                resolved = _resolve_safe_path(shot_path, self.workspace_root)
                                dims = _image_dimensions(resolved, runner=self._runner)
                            except Exception:
                                dims = {}
                            width_px = int(dims.get("width_px") or 0)
                            height_px = int(dims.get("height_px") or 0)
                            if width_px > 0 and height_px > 0:
                                px = {"x": gx / 1000.0 * width_px, "y": gy / 1000.0 * height_px}
                                return {
                                    "found": True,
                                    "method": "vlm",
                                    "confidence": float(parsed.get("confidence") or 0.5),
                                    "matched_text": str(parsed.get("text") or ""),
                                    "image_path": shot_path,
                                    "display_scale": scale,
                                    "box_px": {"x": px["x"], "y": px["y"], "width": 0.0, "height": 0.0},
                                    "center_points": {
                                        "x": round(px["x"] / scale, 1),
                                        "y": round(px["y"] / scale, 1),
                                    },
                                    "vlm_analysis": analysis,
                                    "ax_note": ax_error or "Grounded via VLM coordinates (verify before trusting).",
                                }
                    except (TypeError, ValueError):
                        pass
            return {
                "found": False,
                "method": "vlm_hint",
                "image_path": shot_path,
                "vlm_analysis": analysis,
                "ax_note": ax_error,
            }

        return {
            "found": False,
            "method": "none",
            "query": clean_q,
            "image_path": shot_path,
            "ax_note": ax_error or "Element not found in AX tree or Vision OCR.",
        }

    def compare_screenshots(self, path_a: str, path_b: str) -> dict[str, Any]:
        """Deterministic visual change check via SHA-256 + byte delta."""
        file_a = _resolve_safe_path(path_a, self.workspace_root)
        file_b = _resolve_safe_path(path_b, self.workspace_root)
        if not file_a.exists() or not file_b.exists():
            raise FileNotFoundError("Both screenshot paths must exist to compare visual state.")
        hash_a = compute_file_sha256(file_a)
        hash_b = compute_file_sha256(file_b)
        return {
            "changed": hash_a != hash_b,
            "sha256_before": hash_a,
            "sha256_after": hash_b,
            "size_before": file_a.stat().st_size,
            "size_after": file_b.stat().st_size,
        }

    def observe_state(
        self,
        *,
        app_name: str | None = None,
        include_tree: bool = False,
        include_screenshot: bool = False,
        include_ocr: bool = False,
    ) -> dict[str, Any]:
        """Build a structured perception snapshot (active app, windows, optional AX/screenshot/OCR)."""
        snapshot: dict[str, Any] = {
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            snapshot["frontmost"] = self.get_active_window()
        except NativeError as exc:
            snapshot["frontmost_error"] = str(exc)

        try:
            win_data = self.list_windows(on_screen_only=True)
            snapshot["window_count"] = len(win_data.get("windows", []))
            snapshot["windows"] = win_data.get("windows", [])[:15]
            snapshot["titles_visible"] = win_data.get("titles_visible", False)
        except NativeError as exc:
            snapshot["windows_error"] = str(exc)

        if include_tree:
            try:
                tree = self.inspect_accessibility_tree(app_name=app_name, max_depth=8, max_nodes=120)
                snapshot["accessibility_elements"] = tree.get("elements", [])
            except NativeError as exc:
                snapshot["accessibility_error"] = str(exc)
                snapshot["accessibility_error_code"] = exc.code

        if include_screenshot:
            try:
                shot = self.capture_screen()
                snapshot["screenshot"] = shot
                if include_ocr:
                    snapshot["ocr"] = self.ocr_screenshot(shot["saved_path"], fast=True)
            except Exception as exc:
                snapshot["screenshot_error"] = str(exc)

        return snapshot
