"""Real Backend-Backed Integrations Hub (Gmail, Google Calendar, and honest unavailable states).

Every control connects directly to `GoogleOAuthClient`, `GmailService`, and
`CalendarService`. No fake connected states, no hardcoded accounts, and no
dead buttons: unconfigured services explain the exact environment variable
prerequisites and disable actions that cannot run yet.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.integrations.errors import IntegrationError
from app.integrations.google_oauth import CALENDAR_SCOPES, GMAIL_SCOPES
from app.ui.components import StatusBadge
from app.ui.theme import RivoTokens


class IntegrationsView(QWidget):
    """Manage real external integrations with honest status, scopes & OAuth controls."""

    status_message = Signal(str)

    def __init__(self, get_runtime: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._get_runtime = get_runtime

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel("Integrations")
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        sub = QLabel(
            "Official OAuth API connectors stored in your private vault (0600). "
            "External sends always require explicit approval with full preview."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY};")
        tcol.addWidget(title)
        tcol.addWidget(sub)

        self.refresh_btn = QPushButton("Refresh Status")
        self.refresh_btn.setObjectName("secondaryBtn")
        self.refresh_btn.clicked.connect(self.refresh)
        hdr.addLayout(tcol, stretch=1)
        hdr.addWidget(self.refresh_btn)
        root.addLayout(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 4, 0)
        bl.setSpacing(12)

        # ── Gmail Card ────────────────────────────────────────────────────
        self.gmail_card = QFrame()
        self.gmail_card.setObjectName("surfaceCard")
        gl = QVBoxLayout(self.gmail_card)
        gl.setContentsMargins(16, 14, 16, 14)
        gl.setSpacing(8)

        g_hdr = QHBoxLayout()
        g_title = QLabel("Gmail (Official REST API + OAuth 2.0 PKCE)")
        g_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        self.gmail_badge = StatusBadge("not_configured", "Not Configured")
        g_hdr.addWidget(g_title)
        g_hdr.addStretch()
        g_hdr.addWidget(self.gmail_badge)
        gl.addLayout(g_hdr)

        self.gmail_meta_lbl = QLabel("Checking Gmail connection status…")
        self.gmail_meta_lbl.setWordWrap(True)
        self.gmail_meta_lbl.setStyleSheet(
            f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY}; font-family: {RivoTokens.FONT_MONO};"
        )
        gl.addWidget(self.gmail_meta_lbl)

        self.gmail_scopes_lbl = QLabel(
            "Minimum scopes: gmail.readonly + gmail.compose (drafts & explicit-approval send only)"
        )
        self.gmail_scopes_lbl.setWordWrap(True)
        self.gmail_scopes_lbl.setStyleSheet(f"font-size: 11.5px; color: {RivoTokens.TEXT_MUTED};")
        gl.addWidget(self.gmail_scopes_lbl)

        self.oauth_url_input = QLineEdit()
        self.oauth_url_input.setReadOnly(True)
        self.oauth_url_input.setVisible(False)
        self.oauth_url_input.setPlaceholderText("Google OAuth consent URL appears here when connecting…")
        gl.addWidget(self.oauth_url_input)

        g_btns = QHBoxLayout()
        self.gmail_connect_btn = QPushButton("Connect Gmail")
        self.gmail_connect_btn.clicked.connect(lambda: self._on_connect(include_calendar=False))

        self.gmail_disconnect_btn = QPushButton("Disconnect")
        self.gmail_disconnect_btn.setObjectName("dangerBtn")
        self.gmail_disconnect_btn.setEnabled(False)
        self.gmail_disconnect_btn.clicked.connect(self._on_disconnect)

        g_btns.addWidget(self.gmail_connect_btn)
        g_btns.addWidget(self.gmail_disconnect_btn)
        g_btns.addStretch()
        gl.addLayout(g_btns)
        bl.addWidget(self.gmail_card)

        # ── Google Calendar Card ──────────────────────────────────────────
        self.cal_card = QFrame()
        self.cal_card.setObjectName("surfaceCard")
        cl = QVBoxLayout(self.cal_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)

        c_hdr = QHBoxLayout()
        c_title = QLabel("Google Calendar (Optional Incremental Scope)")
        c_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        self.cal_badge = StatusBadge("not_configured", "Scope Not Granted")
        c_hdr.addWidget(c_title)
        c_hdr.addStretch()
        c_hdr.addWidget(self.cal_badge)
        cl.addLayout(c_hdr)

        self.cal_meta_lbl = QLabel("Requires explicit opt-in scope: calendar.events")
        self.cal_meta_lbl.setWordWrap(True)
        self.cal_meta_lbl.setStyleSheet(
            f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY}; font-family: {RivoTokens.FONT_MONO};"
        )
        cl.addWidget(self.cal_meta_lbl)

        c_btns = QHBoxLayout()
        self.cal_connect_btn = QPushButton("Connect Gmail + Calendar")
        self.cal_connect_btn.setObjectName("secondaryBtn")
        self.cal_connect_btn.clicked.connect(lambda: self._on_connect(include_calendar=True))
        c_btns.addWidget(self.cal_connect_btn)
        c_btns.addStretch()
        cl.addLayout(c_btns)
        bl.addWidget(self.cal_card)

        # ── Planned / Unavailable Connectors (Honest UI, zero fake buttons) ─
        future_card = QFrame()
        future_card.setObjectName("subtleCard")
        fl = QVBoxLayout(future_card)
        fl.setContentsMargins(16, 12, 16, 12)
        fl.setSpacing(6)
        fh = QLabel("FUTURE CONNECTORS (NOT YET IMPLEMENTED)")
        fh.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        fl.addWidget(fh)
        for name, desc in (
            ("Google Contacts", "Planned — API connector not yet wired."),
            ("Slack", "Planned — OAuth workspace integration not yet wired."),
        ):
            row = QHBoxLayout()
            nl = QLabel(f"<b>{name}</b> — {desc}")
            nl.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY};")
            b = StatusBadge("pending", "Unavailable")
            row.addWidget(nl, stretch=1)
            row.addWidget(b)
            fl.addLayout(row)
        bl.addWidget(future_card)
        bl.addStretch()

        scroll.setWidget(body)
        root.addWidget(scroll, stretch=1)

    def refresh(self) -> None:
        rt = self._get_runtime()
        if not rt:
            return
        gmail = rt.get("gmail")
        cal = rt.get("calendar")

        if gmail is not None:
            st = gmail.status()
            configured = bool(st.get("configured"))
            connected = bool(st.get("connected"))
            auth_info = st.get("authorization") or {}
            auth_status = str(auth_info.get("status") or "")

            if connected:
                self.gmail_badge.set_status(
                    "ready" if st.get("scopes_ready") else "waiting_approval",
                    "Connected" if st.get("scopes_ready") else "Connected (Scopes Incomplete)",
                )
                acct = st.get("account_email") or "(email unavailable)"
                perm_str = "0600 OK" if st.get("permissions_ok") else f"mode={st.get('file_mode', '?')}"
                scopes_short = ", ".join(s.rsplit("/", 1)[-1] for s in (st.get("scopes") or [])) or "none"
                self.gmail_meta_lbl.setText(
                    f"Account: {acct} · Store: {perm_str}\nGranted scopes: {scopes_short}"
                )
                self.gmail_connect_btn.setText("Reconnect Gmail")
                self.gmail_connect_btn.setEnabled(configured)
                self.gmail_disconnect_btn.setEnabled(True)
                self.oauth_url_input.setVisible(False)
            elif auth_status == "awaiting_callback":
                self.gmail_badge.set_status("waiting_approval", "Awaiting OAuth")
                self.gmail_meta_lbl.setText(
                    "Loopback OAuth listener is active. Open the consent URL below in your browser, "
                    "approve the scopes, then click Refresh Status."
                )
                self.oauth_url_input.setText(str(auth_info.get("auth_url") or ""))
                self.oauth_url_input.setVisible(True)
                self.gmail_connect_btn.setEnabled(configured)
                self.gmail_disconnect_btn.setEnabled(False)
            elif not configured:
                self.gmail_badge.set_status("not_configured", "Not Configured")
                self.gmail_meta_lbl.setText(
                    str(
                        st.get("configure_instructions")
                        or "Set RIVO_GOOGLE_CLIENT_ID in your environment to enable Google OAuth."
                    )
                )
                self.gmail_connect_btn.setText("Connect Gmail (Requires Client ID)")
                self.gmail_connect_btn.setEnabled(False)
                self.gmail_disconnect_btn.setEnabled(False)
                self.oauth_url_input.setVisible(False)
            else:
                self.gmail_badge.set_status("pending", "Not Connected")
                self.gmail_meta_lbl.setText(
                    "Google OAuth client is configured. Click Connect Gmail to start local PKCE authorization."
                )
                self.gmail_connect_btn.setText("Connect Gmail")
                self.gmail_connect_btn.setEnabled(True)
                self.gmail_disconnect_btn.setEnabled(False)
                if auth_status == "error" and auth_info.get("error"):
                    self.gmail_badge.set_status("error", "Auth Error")
                    self.gmail_meta_lbl.setText(f"Last OAuth error: {auth_info['error']}")

        if cal is not None:
            cst = cal.status()
            configured = bool(cst.get("configured"))
            ready = bool(cst.get("scopes_ready"))
            if ready:
                self.cal_badge.set_status("ready", "Connected")
                self.cal_meta_lbl.setText(
                    f"Account: {cst.get('account_email') or 'connected'} · "
                    "Capabilities: list_events (read), create_event (approval-gated + verified)"
                )
                self.cal_connect_btn.setText("Reconnect Gmail + Calendar")
                self.cal_connect_btn.setEnabled(configured)
            elif not configured:
                self.cal_badge.set_status("not_configured", "Not Configured")
                self.cal_meta_lbl.setText("Set RIVO_GOOGLE_CLIENT_ID first to authorize Google Calendar.")
                self.cal_connect_btn.setEnabled(False)
            else:
                self.cal_badge.set_status("pending", "Scope Not Granted")
                self.cal_meta_lbl.setText(
                    "Calendar scope (calendar.events) is opt-in and not granted yet. "
                    "Click below to authorize Gmail + Calendar."
                )
                self.cal_connect_btn.setEnabled(True)

    def _on_connect(self, *, include_calendar: bool) -> None:
        rt = self._get_runtime()
        oauth = rt.get("oauth") if rt else None
        if oauth is None:
            return
        scopes = tuple(dict.fromkeys(GMAIL_SCOPES + (CALENDAR_SCOPES if include_calendar else ())))
        try:
            res = oauth.start_background_authorization(scopes=scopes)
            self.oauth_url_input.setText(str(res.get("auth_url") or ""))
            self.oauth_url_input.setVisible(True)
            self.status_message.emit("OAuth loopback listener started — open the consent URL to connect.")
        except IntegrationError as exc:
            self.gmail_badge.set_status("error", "Error")
            self.gmail_meta_lbl.setText(exc.message)
            self.status_message.emit(f"OAuth error: {exc.message}")
        self.refresh()

    def _on_disconnect(self) -> None:
        rt = self._get_runtime()
        oauth = rt.get("oauth") if rt else None
        if oauth is None:
            return
        oauth.revoke()
        self.oauth_url_input.clear()
        self.oauth_url_input.setVisible(False)
        self.status_message.emit("Google account disconnected and local token deleted.")
        self.refresh()
