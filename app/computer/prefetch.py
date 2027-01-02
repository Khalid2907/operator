"""Speculative pre-observation cache for SkyDive-style low-latency voice desktop control.

Instead of waiting until speech ends + ASR finalizes + the agent starts before calling
macOS `frontmost` and Accessibility tree inspection (~150-400 ms dead time), Rivo
speculatively warms a lightweight desktop context snapshot in a single coalesced
background thread the instant `speech_detected` / `partial` / Push-to-Talk begins.

When `Orchestrator.run()` or `try_instant_command()` runs moments later, it consumes
the fresh cached snapshot in ~0.01 ms. Stale snapshots (> TTL) are automatically ignored.
Zero screenshots or raw audio are persisted on disk.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

from app.computer.perception import PerceptionEngine

BROWSER_APP_NAMES: frozenset[str] = frozenset(
    {
        "safari",
        "google chrome",
        "chrome",
        "arc",
        "brave browser",
        "brave",
        "firefox",
        "microsoft edge",
        "edge",
        "opera",
        "vivaldi",
        "orion",
        "zen",
        "zen browser",
        "dia",
        "chromium",
        "comet",
    }
)


def is_browser_app(app_name: str) -> bool:
    """True when `app_name` identifies a desktop web browser (for browser-scoped shortcuts)."""
    low = (app_name or "").strip().lower()
    if not low:
        return False
    if low in BROWSER_APP_NAMES:
        return True
    return any(b in low for b in ("safari", "chrome", "firefox", "brave", "edge", "arc"))


@dataclass(frozen=True)
class PrefetchedScreenContext:
    active_app: str
    window_title: str
    is_rivo_self: bool
    is_browser: bool
    ax_elements: tuple[dict[str, str], ...]
    captured_at: float
    elapsed_ms: int

    def age_seconds(self, *, now: float | None = None) -> float:
        cur = time.monotonic() if now is None else now
        return max(0.0, cur - self.captured_at)

    def is_fresh(self, max_age_s: float = 3.0, *, now: float | None = None) -> bool:
        return self.age_seconds(now=now) <= max_age_s

    def format_prompt_block(self) -> str:
        """Render a compact, token-efficient desktop context block for the orchestrator prompt."""
        if not self.active_app:
            return ""
        win_part = f" | Window: {self.window_title}" if self.window_title else ""
        if self.is_rivo_self:
            head = (
                f"User desktop app behind Rivo HUD (prefetched): App={self.active_app}{win_part} "
                "(do NOT focus Python/Rivo itself)"
            )
        else:
            head = f"Live desktop focus right now (prefetched): App={self.active_app}{win_part}"
        if not self.ax_elements:
            return head
        items = ", ".join(
            f"{el.get('role', 'el')}:{el.get('title', '')}"
            for el in self.ax_elements[:10]
            if el.get("title")
        )
        if not items:
            return head
        return f"{head}\nVisible interactive elements ({self.active_app}): {items}"


class ScreenContextPrefetcher:
    """Single-flight background desktop context prefetcher triggered on speech onset."""

    def __init__(
        self,
        perception: PerceptionEngine | None,
        *,
        ttl_seconds: float = 3.0,
        min_refresh_interval_s: float = 0.6,
        include_ax: bool = True,
        max_ax_elements: int = 12,
    ) -> None:
        self._perception = perception
        self.ttl_seconds = max(0.5, float(ttl_seconds))
        self.min_refresh_interval_s = max(0.1, float(min_refresh_interval_s))
        self.include_ax = include_ax
        self.max_ax_elements = max(1, min(30, max_ax_elements))

        self._lock = threading.Lock()
        self._latest: PrefetchedScreenContext | None = None
        self._inflight = False
        self._triggers = 0
        self._hits = 0
        self._misses = 0

    def invalidate(self) -> None:
        with self._lock:
            self._latest = None

    def capture_now(self) -> PrefetchedScreenContext | None:
        """Synchronously capture lightweight active-window + optional shallow AX summary."""
        if self._perception is None:
            return None
        t0 = time.perf_counter()
        try:
            front = self._perception.get_active_window()
        except Exception:
            return None

        is_rivo_self = bool(front.get("is_rivo_self"))
        behind = front.get("target_app_behind_rivo")
        if is_rivo_self and isinstance(behind, dict) and behind.get("app"):
            app_name = str(behind.get("app") or "").strip()
            win_title = str(behind.get("title") or "").strip()
        else:
            app_name = str((front.get("app") or {}).get("name") or "").strip()
            win_title = str(front.get("window_title") or "").strip()
            if app_name in {"Rivo", "Python"}:
                app_name = ""

        ax_summary: list[dict[str, str]] = []
        if self.include_ax and app_name and hasattr(self._perception, "inspect_accessibility_tree"):
            try:
                tree = self._perception.inspect_accessibility_tree(
                    app_name=app_name,
                    max_depth=3,
                    max_nodes=max(10, self.max_ax_elements),
                    interactive_only=True,
                )
                raw_els = (
                    tree.get("elements") or tree.get("nodes")
                    if isinstance(tree, dict)
                    else None
                )
                if isinstance(raw_els, list):
                    for el in raw_els[: self.max_ax_elements]:
                        if not isinstance(el, dict):
                            continue
                        label = str(el.get("title") or el.get("description") or el.get("value") or "").strip()
                        role = str(el.get("role") or "").replace("AX", "").strip()
                        if label:
                            ax_summary.append({"role": role or "Item", "title": label[:48]})
            except Exception:
                pass

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        snap = PrefetchedScreenContext(
            active_app=app_name,
            window_title=win_title,
            is_rivo_self=is_rivo_self,
            is_browser=is_browser_app(app_name),
            ax_elements=tuple(ax_summary),
            captured_at=time.monotonic(),
            elapsed_ms=elapsed_ms,
        )
        with self._lock:
            self._latest = snap
        return snap

    def trigger_async(self, *, force: bool = False) -> bool:
        """Start a coalesced background prefetch on speech onset. Returns True if scheduled."""
        if self._perception is None:
            return False
        with self._lock:
            if self._inflight:
                return False
            if (
                not force
                and self._latest is not None
                and self._latest.is_fresh(self.min_refresh_interval_s)
            ):
                return False
            self._inflight = True
            self._triggers += 1

        def _worker() -> None:
            try:
                self.capture_now()
            finally:
                with self._lock:
                    self._inflight = False

        threading.Thread(target=_worker, name="rivo-screen-prefetch", daemon=True).start()
        return True

    def peek_fresh(self, *, max_age_s: float | None = None) -> PrefetchedScreenContext | None:
        limit = self.ttl_seconds if max_age_s is None else max_age_s
        with self._lock:
            snap = self._latest
        if snap is not None and snap.is_fresh(limit):
            return snap
        return None

    def consume_fresh(self, *, max_age_s: float | None = None) -> PrefetchedScreenContext | None:
        """Return and record a hit for a fresh prefetched snapshot, or None if stale/empty."""
        limit = self.ttl_seconds if max_age_s is None else max_age_s
        with self._lock:
            snap = self._latest
            if snap is not None and snap.is_fresh(limit):
                self._hits += 1
                return snap
            self._misses += 1
            return None

    def stats(self) -> dict[str, Any]:
        with self._lock:
            snap = self._latest
            return {
                "triggers": self._triggers,
                "hits": self._hits,
                "misses": self._misses,
                "last_elapsed_ms": snap.elapsed_ms if snap is not None else 0,
                "active_app": snap.active_app if snap is not None else "",
                "fresh": snap is not None and snap.is_fresh(self.ttl_seconds),
            }
