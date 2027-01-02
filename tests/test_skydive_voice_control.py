"""Comprehensive tests for SkyDive-grade voice control, semantic VAD, pre-observation,
model routing, live mid-action steering, voice approval revision, and double-Esc kill switch."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication

from app.agent.orchestrator import Orchestrator
from app.computer.handoff import HandoffController
from app.computer.navigation_mode import NavigationController
from app.computer.prefetch import ScreenContextPrefetcher, is_browser_app
from app.llm.profiles import InferenceProfile, get_profile
from app.llm.router import ModelRouter
from app.security.permissions import PermissionChecker
from app.tools.registry import ToolRegistry
from app.voice.coordinator import VoiceSessionCoordinator
from app.voice.fast_path import ScrollMomentumState, try_instant_command
from app.voice.semantic_vad import (
    classify_utterance_completeness,
    is_backchannel_filler,
    is_guide_intent,
    parse_navigation_mode_voice,
)

# ── 1. Semantic End-of-Turn VAD, Backchannel & Guide Intent ──────────────────


def test_semantic_vad_fast_complete_incomplete_and_backchannel() -> None:
    # Fast definitive commands snap quickly (EN + Egyptian Arabic)
    for phrase in ("scroll down", "next tab", "open Safari", "guide mode", "stop", "انزل تحت", "وقف"):
        res = classify_utterance_completeness(phrase)
        assert res.state == "complete_fast", phrase
        assert res.recommended_silence_s <= 0.6

    # Hanging mid-sentence clauses extend silence window so long commands aren't truncated
    for phrase in (
        "open Safari and",
        "send an email to",
        "search for branding agencies in",
        "Hey Rivo",
        "open Notes...",
        "افتح سفاري و",
        "ابعت ايميل ل",
    ):
        res = classify_utterance_completeness(phrase)
        assert res.state == "incomplete", phrase
        assert res.recommended_silence_s >= 2.4

    # Backchannel fillers detected cleanly in EN & AR
    for filler in ("uh-huh", "mm-hmm", "yeah", "ok ok", "got it", "تمام", "اها", "ماشي"):
        assert is_backchannel_filler(filler) is True, filler
        assert classify_utterance_completeness(filler).state == "backchannel", filler

    assert is_backchannel_filler("click the Save button") is False
    assert is_backchannel_filler("stop") is False


def test_guide_intent_and_voice_navigation_mode_parsing() -> None:
    assert is_guide_intent("Show me where the Export button is") is True
    assert is_guide_intent("Where is the Privacy menu?") is True
    assert is_guide_intent("وريني فين زرار الاعدادات") is True
    assert is_guide_intent("Click Export now") is False

    assert parse_navigation_mode_voice("guide mode") == "guide"
    assert parse_navigation_mode_voice("Hey Rivo, switch to drive mode") == "drive"
    assert parse_navigation_mode_voice("enable background mode") == "background"
    assert parse_navigation_mode_voice("dry run mode") == "dry-run"
    assert parse_navigation_mode_voice("وضع الارشاد") == "guide"
    assert parse_navigation_mode_voice("وضع التحكم") == "drive"
    assert parse_navigation_mode_voice("open Safari") is None


# ── 2. Expanded Bilingual Zero-LLM Reflex Grammar ────────────────────────────


class _FakeDesktop:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def scroll(self, dx: int = 0, dy: int = -5, x: float | None = None, y: float | None = None) -> dict[str, Any]:
        self.calls.append(("scroll", dx, dy))
        return {"ok": True, "dy": dy}

    def press_key(self, key: str, modifiers: list[str] | None = None) -> dict[str, Any]:
        self.calls.append(("press", key, list(modifiers or [])))
        return {"ok": True, "key": key}

    def type_text(self, text: str, multiline_safe: bool = False) -> dict[str, Any]:
        self.calls.append(("type", text))
        return {"ok": True, "chars": len(text)}

    def focus_window(self, app_name: str, launch_if_closed: bool = True) -> dict[str, Any]:
        self.calls.append(("focus", app_name))
        return {"ok": True, "app": app_name}


def test_browser_scoped_shortcuts_and_scroll_momentum() -> None:
    d = _FakeDesktop()
    mom = ScrollMomentumState(ttl_seconds=15.0)

    # Browser-scoped shortcuts fire in Safari
    assert is_browser_app("Safari") is True
    assert is_browser_app("Xcode") is False

    r_back = try_instant_command("go back", desktop=d, active_app="Safari", momentum=mom)
    assert r_back is not None and r_back["action"] == "instant_browser_back"
    assert d.calls[-1] == ("press", "[", ["command"])

    r_reload = try_instant_command("اعمل ريفريش", desktop=d, active_app="Google Chrome", momentum=mom)
    assert r_reload is not None and r_reload["action"] == "instant_browser_reload"
    assert d.calls[-1] == ("press", "r", ["command"])

    r_new = try_instant_command("تاب جديد", desktop=d, active_app="Safari", momentum=mom)
    assert r_new is not None and r_new["action"] == "instant_browser_new_tab"
    assert d.calls[-1] == ("press", "t", ["command"])

    r_find = try_instant_command("find pricing", desktop=d, active_app="Safari", momentum=mom)
    assert r_find is not None and r_find["action"] == "instant_browser_find"
    assert d.calls[-2:] == [("press", "f", ["command"]), ("type", "pricing")]

    # Safety: Cmd+R / Cmd+[ MUST NOT fire in Xcode or Mail!
    d.calls.clear()
    assert try_instant_command("reload", desktop=d, active_app="Xcode", momentum=mom) is None
    assert try_instant_command("go back", desktop=d, active_app="Mail", momentum=mom) is None
    assert d.calls == []

    # Global undo (EN + AR)
    r_undo = try_instant_command("تراجع", desktop=d, active_app="Notes", momentum=mom)
    assert r_undo is not None and r_undo["action"] == "instant_undo"
    assert d.calls[-1] == ("press", "z", ["command"])

    # Arabic scroll + 15-second momentum repeat
    r_scroll = try_instant_command("انزل تحت 4", desktop=d, momentum=mom)
    assert r_scroll is not None and d.calls[-1] == ("scroll", 0, 160)

    r_more = try_instant_command("a little more", desktop=d, momentum=mom)
    assert r_more is not None and r_more["action"] == "instant_scroll_repeat"
    assert d.calls[-1] == ("scroll", 0, 80)

    r_again = try_instant_command("كمان", desktop=d, momentum=mom)
    assert r_again is not None and d.calls[-1] == ("scroll", 0, 80)

    # Unquoted type works; multi-step type falls through to LLM
    r_type = try_instant_command("type hello team", desktop=d, momentum=mom)
    assert r_type is not None and d.calls[-1] == ("type", "hello team")
    assert try_instant_command("type hello and press enter", desktop=d, momentum=mom) is None


def test_instant_mode_switch_and_guide_mutation_guard() -> None:
    d = _FakeDesktop()
    handoff = HandoffController()
    handoff.set_navigation_controller(NavigationController(initial_mode="background"))

    r_guide = try_instant_command("guide mode", desktop=d, handoff=handoff)
    assert r_guide is not None and r_guide["action"] == "instant_navigation_mode"
    assert handoff.navigation_mode == "guide"

    # Mutating instant actions MUST NOT post while in Guide mode
    assert try_instant_command("scroll down", desktop=d, handoff=handoff) is None
    assert try_instant_command("undo", desktop=d, handoff=handoff) is None
    assert d.calls == []

    # Non-mutating queries and switching back to Drive STILL work instantly in Guide mode
    assert try_instant_command("what time is it?", desktop=d, handoff=handoff) is not None
    r_drive = try_instant_command("drive mode", desktop=d, handoff=handoff)
    assert r_drive is not None and handoff.navigation_mode == "drive"


# ── 3. Speculative Pre-Observation + Orchestrator Guide/Voice Profiles ───────


class _FakePerception:
    def __init__(self) -> None:
        self.window_calls = 0

    def get_active_window(self) -> dict[str, Any]:
        self.window_calls += 1
        return {
            "is_rivo_self": True,
            "app": {"name": "Rivo"},
            "target_app_behind_rivo": {"app": "Safari", "title": "OpenAI Docs"},
        }

    def inspect_accessibility_tree(
        self,
        *,
        app_name: str | None = None,
        max_depth: int = 3,
        max_nodes: int = 250,
        interactive_only: bool = True,
    ) -> dict[str, Any]:
        return {
            "elements": [
                {"role": "AXButton", "title": "Downloads"},
                {"role": "AXTextField", "title": "Address and Search"},
            ]
        }


class _RecordingProvider:
    model = "qwen3.5:4b"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def capabilities(self) -> dict[str, bool]:
        return {"tools": True, "streaming": True, "profiles": True, "vision": True, "metrics": True}

    def chat_with_profile(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        profile: InferenceProfile,
        model: str | None = None,
        on_token: Any = None,
    ) -> dict[str, Any]:
        self.calls.append({"messages": messages, "profile": profile, "model": model, "tools": tools})
        return {"role": "assistant", "content": "Done."}

    def last_metrics_dict(self) -> dict[str, Any] | None:
        return {"prompt_tokens": 50, "eval_tokens": 8, "tokens_per_sec": 35.0}


def test_prefetcher_and_orchestrator_voice_and_guide_modes() -> None:
    perc = _FakePerception()
    prefetcher = ScreenContextPrefetcher(perc, ttl_seconds=5.0)  # type: ignore[arg-type]
    snap = prefetcher.capture_now()
    assert snap is not None
    assert snap.active_app == "Safari"
    assert snap.is_browser is True
    assert "Downloads" in snap.format_prompt_block()
    assert perc.window_calls == 1

    handoff = HandoffController()
    handoff.set_navigation_controller(NavigationController(initial_mode="drive"))
    provider = _RecordingProvider()
    router = ModelRouter(
        "qwen3.5:9b",
        mode="auto",
        installed_models=["qwen3.5:2b", "qwen3.5:4b", "rivo-personal:latest", "qwen3.5:9b"],
    )
    orch = Orchestrator(
        client=provider,  # type: ignore[arg-type]
        registry=ToolRegistry(),
        permissions=PermissionChecker(),
        system_prompt="Base prompt.",
        handoff=handoff,
        perception=perc,  # type: ignore[arg-type]
        prefetcher=prefetcher,
        model_router=router,
        provider=provider,  # type: ignore[arg-type]
    )

    # Voice turn consumes fresh prefetcher without calling perception.get_active_window() again!
    ans = orch.run("Click Downloads on this screen", voice_origin=True)
    assert ans == "Done."
    assert perc.window_calls == 1  # zero extra frontmost IPC call!
    assert orch.last_run_metrics["prefetch_hit"] is True
    assert orch.last_run_metrics["voice_origin"] is True
    assert provider.calls[-1]["profile"].name == "voice_control"
    assert provider.calls[-1]["profile"].num_predict == 512
    assert "[VOICE INTERACTION]" in provider.calls[-1]["messages"][0]["content"]
    assert "Visible interactive elements (Safari)" in provider.calls[-1]["messages"][0]["content"]
    # Heavy 9B primary dropped down to fast local model for short voice control!
    assert provider.calls[-1]["model"] in {"qwen3.5:2b", "qwen3.5:4b", "rivo-personal:latest"}

    # Guide-intent prompt automatically engages Guide profile & prompt directive
    orch.run("Show me where the Downloads button is", voice_origin=True)
    assert provider.calls[-1]["profile"].name == "guide"
    assert "[ACTIVE NAVIGATION MODE: GUIDE]" in provider.calls[-1]["messages"][0]["content"]
    assert orch.last_run_metrics["navigation_mode"] == "guide"


def test_model_router_and_profiles_for_voice_and_guide() -> None:
    vc = get_profile("voice_control")
    gd = get_profile("guide")
    assert vc.repeat_penalty == 1.0 and vc.think is False and vc.to_ollama_options()["num_predict"] == 512
    assert gd.repeat_penalty == 1.0 and gd.think is False and gd.to_ollama_options()["num_predict"] == 384

    # Resident 4B stays resident (no unnecessary swap thrashing on 16 GB RAM!)
    r4 = ModelRouter(
        "qwen3.5:4b",
        mode="auto",
        installed_models=["qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b"],
    )
    assert r4.select("voice_control", goal="Click Save", tools_attached=True).model == "qwen3.5:4b"
    assert r4.select("voice_control", goal="What is 2+2", tools_attached=False).model == "qwen3.5:2b"
    assert r4.select("guide", goal="Where is Export?", tools_attached=True).model == "qwen3.5:4b"

    # Heavy 9B drops to fast 4B for short voice clicks & Guide annotations
    r9 = ModelRouter(
        "qwen3.5:9b",
        mode="auto",
        installed_models=["qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b"],
    )
    assert r9.select("voice_control", goal="Click Save", tools_attached=True).model == "qwen3.5:4b"
    assert r9.select("guide", goal="Where is Export?", tools_attached=True).model == "qwen3.5:4b"


# ── 4. VoiceSessionCoordinator Backchannel Guard & Mode Switch ───────────────


def test_coordinator_backchannel_guard_and_mode_switch() -> None:
    handoff = HandoffController()
    handoff.set_navigation_controller(NavigationController(initial_mode="background"))
    handoff.begin_agent_control("Research branding agencies")
    coord = VoiceSessionCoordinator(handoff=handoff)

    # Backchannel filler while acting MUST be ignored without interrupting!
    out_bc = coord.finalize_utterance("uh-huh", push_to_talk=True)
    assert out_bc.action == "ignored"
    assert out_bc.reason == "backchannel_during_execution"
    assert handoff.is_acting() is True

    # Voice navigation mode switch succeeds cleanly
    out_mode = coord.finalize_utterance("switch to guide mode", push_to_talk=True)
    assert out_mode.action == "mode_switched"
    assert handoff.navigation_mode == "guide"


# ── 5. Desktop UI Live Steering, Voice Approval Revision & Double-Esc Kill ───


class _FakeRunningWorker:
    def isRunning(self) -> bool:
        return True


def test_ui_live_voice_steering_approval_revision_and_double_esc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    monkeypatch.setenv("RIVO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("RIVO_DB_PATH", str(tmp_path / "skydive_ui.db"))
    monkeypatch.setenv("RIVO_FS_ROOTS", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)

    from app.ui.window import RivoMainWindow

    win = RivoMainWindow(show_hud=False, start_in_background=False)
    try:
        handoff: HandoffController = win._rt["handoff"]
        handoff.begin_agent_control("Open Safari and search pricing")
        win._worker = _FakeRunningWorker()  # type: ignore[assignment]
        win._task_audio_blocked = True

        # 1. Live mid-action steering via voice final MUST work while worker is running!
        # Correction cue ("actually ...") cleanly strips the filler and pivots live without killing worker!
        win._on_voice_final("actually search Cairo branding agencies")
        redirects = handoff.pop_redirects()
        assert redirects == ["search Cairo branding agencies"]

        win._on_voice_final("scroll to the pricing table")
        assert handoff.pop_redirects() == ["scroll to the pricing table"]

        # 2. Casual backchannel via barge-in MUST NOT pause or cancel active task!
        win._on_barge_in_received("uh-huh")
        assert handoff.is_acting() is True
        assert handoff.pop_redirects() == []

        # 3. Live voice mode switch works mid-task!
        win._on_voice_final("guide mode")
        assert handoff.navigation_mode == "guide"
        assert win.mode_btn.text() == "Guide"

        # 4. Pending approval unblocks voice & supports live voice draft revision!
        resolved: list[bool] = []
        monkeypatch.setattr(win.approval_bridge, "resolve", lambda ok: resolved.append(ok))
        win._on_approval_requested("gmail_send_draft", '{"draft_id": "d1"}')
        assert win._pending_approval is True
        assert win._voice_input_blocked() is False

        win._on_voice_final("make it shorter and mention Friday")
        assert not win._pending_approval
        assert resolved == [False]  # stale send digest denied!
        rev_redirects = handoff.pop_redirects()
        assert len(rev_redirects) == 1 and "make it shorter and mention Friday" in rev_redirects[0]

        # 5. Explicit voice approval approves cleanly
        resolved.clear()
        win._on_approval_requested("gmail_send_draft", '{"draft_id": "d2"}')
        win._on_barge_in_received("approve")
        assert not win._pending_approval
        assert resolved == [True]

        # 6. SkyDive Double-Esc Hardware Kill Switch (< 1.0 s)
        handoff.begin_agent_control("Controlling Safari")
        win._last_esc_ts = 0.0
        win._on_interrupt()  # 1st Esc pauses
        assert handoff.is_paused() is True

        # Reset back to acting to prove rapid 2nd Esc within 1.0 s hard-cancels directly!
        handoff.begin_agent_control("Controlling Safari")
        win._last_esc_ts = time.monotonic()
        win._on_interrupt()  # 2nd Esc within 1s -> emergency hard cancel!
        assert handoff.is_cancelled() is True
    finally:
        win._worker = None
        win._force_quit = True
        win.close()
        app.processEvents()
