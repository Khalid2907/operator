"""Automated PySide6 offscreen tests for the Rivo Desktop UI/UX Redesign."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("RIVO_DISABLE_WAKE_AUTOSTART", "1")

import pytest
from PySide6.QtWidgets import QApplication

from app.storage.database import TaskStore
from app.ui.markdown_render import (
    extract_code_blocks,
    highlight_code_html,
    markdown_to_html,
)
from app.ui.window import RivoMainWindow
from tests.fixtures.fs_fixture import build_fixture


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_persistent_conversations_crud_and_search(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "conv.db")
    try:
        cid1 = store.create_conversation("Organize Downloads")
        store.append_conversation_message(cid1, "user", "Organize my Downloads folder")
        store.append_conversation_message(
            cid1,
            "assistant",
            "Done — moved 24 files.",
            tools=[{"tool": "execute_directory_organization", "ok": True, "verified": True, "duration_ms": 42}],
        )
        cid2 = store.create_conversation("Python Refactor")
        store.append_conversation_message(cid2, "user", "Refactor asyncio loop")

        all_convs = store.list_conversations()
        assert len(all_convs) == 2

        hits = store.list_conversations(query="Downloads")
        assert len(hits) == 1 and hits[0]["id"] == cid1

        store.rename_conversation(cid1, "Downloads Cleanup")
        assert store.list_conversations(query="Cleanup")[0]["title"] == "Downloads Cleanup"

        msgs = store.get_conversation_messages(cid1)
        assert len(msgs) == 2 and msgs[1]["tools"][0]["verified"] is True

        store.delete_conversation(cid2)
        assert len(store.list_conversations()) == 1
    finally:
        store.close()


def test_markdown_syntax_highlighting_and_code_extraction() -> None:
    md = "Here is a helper:\n\n```python\ndef hello(name):\n    return f'hi {name}'\n```\n"
    blocks = extract_code_blocks(md)
    assert len(blocks) == 1 and blocks[0][0] == "python" and "def hello" in blocks[0][1]

    dark_html = markdown_to_html(md, theme="dark")
    light_html = markdown_to_html(md, theme="light")
    assert "font-weight:600;" in dark_html
    assert "#F4F6FA" in light_html
    assert "color:" in highlight_code_html('{"ok": true, "n": 3}', "json", theme="dark")


def test_main_window_navigation_voice_states_files_and_theme(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "workspace"
    build_fixture(ws)
    monkeypatch.setenv("RIVO_WORKSPACE", str(ws))
    monkeypatch.setenv("RIVO_DB_PATH", str(tmp_path / "ui_test.db"))
    monkeypatch.setenv("RIVO_FS_ROOTS", str(ws))

    win = RivoMainWindow(show_hud=False, start_in_background=False)
    try:
        # Navigate through all 6 destinations cleanly
        for nav_idx in range(6):
            win._navigate_to(nav_idx)
            qapp.processEvents()

        # Verify all 8 explicit voice states render cleanly on VoiceActivityBar & HUD
        for state in (
            "idle",
            "listening",
            "transcribing",
            "understanding",
            "executing",
            "speaking",
            "interrupted",
            "error",
        ):
            win._set_voice_visual_state(state, f"State: {state}")
        win.voice_bar.set_level(0.6)

        # Collapsible sidebar (reduced motion mode -> instant width change)
        win._apply_reduced_motion(True)
        assert win.sidebar.profile_btn.text().strip() == "Profile"
        assert win.sidebar.settings_btn.toolTip().startswith("Settings")
        win.sidebar.settings_btn.click()
        assert win.page_title_lbl.text() == "Settings"
        win.sidebar.profile_btn.click()
        assert win.page_title_lbl.text() == "Memory"
        win.sidebar.set_collapsed(True)
        assert win.sidebar.maximumWidth() == win.sidebar.COLLAPSED_WIDTH
        win.sidebar.set_collapsed(False)
        assert win.sidebar.maximumWidth() == win.sidebar.EXPANDED_WIDTH

        # Editorial messages + ActivityPanel + InlineApprovalBanner
        win._navigate_to(0)
        msg = win._append_message_widget("assistant", "```python\nprint('ok')\n```")
        msg.add_tool_activity("plan_directory_organization", ok=True, verified=True, duration_ms=15)
        assert msg.copy_code_btn.isVisibleTo(msg) is True

        win.activity_panel.begin_task("Organize workspace")
        win.activity_panel.update_plan_progress(
            {"total": 2, "completed": 1, "steps": [{"step_id": "s1", "action": "Dry-run plan", "status": "verified"}]}
        )
        win.activity_panel.add_tool_call(1, "plan_directory_organization", {"path": "."})
        win.activity_panel.update_tool_result("plan_directory_organization", {"ok": True, "verified": True, "duration_ms": 12, "result": {"planned_moves_count": 24}})
        win.activity_panel.set_verification({"verified_actions": 1, "failed_actions": 0, "recovery_attempts": 0, "all_verified": True})

        # Files workspace dry-run Before -> After organization preview on fixture
        win._navigate_to(3)
        win.files_view.root_combo.setCurrentText("Workspace")
        win.files_view.refresh()
        win.files_view._on_plan_organization()
        assert win.files_view.plan_table.rowCount() >= 20
        assert win.files_view.execute_plan_btn.isEnabled() is True

        # Live Light <-> Dark theme toggle propagates across workspace, voice bar & floating HUD
        win._apply_theme("light")
        assert win._theme_mode == "light"
        assert win.voice_bar._theme == "light"
        assert win.hud._theme == "light"
        win._apply_theme("dark")
        assert win._theme_mode == "dark"
        assert win.voice_bar._theme == "dark"
        assert win.hud._theme == "dark"
    finally:
        win._force_quit = True
        win.close()
        qapp.processEvents()
