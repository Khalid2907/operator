"""Phase 3 tests: Google OAuth PKCE, GmailService, CalendarService, tools & approval flow."""

from __future__ import annotations

import base64
import email
import hashlib
import json
import stat
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
import urllib.error
import urllib.request

import pytest

from app.integrations import (
    CALENDAR_SCOPES,
    GMAIL_SCOPES,
    CalendarService,
    GmailService,
    GoogleOAuthClient,
    GoogleOAuthConfig,
    IntegrationCredentialStore,
    IntegrationError,
)
from app.integrations.errors import HttpTransportError
from app.integrations.google_oauth import LoopbackServer, pkce_pair
from app.integrations.http import HttpResult, HttpTransport
from app.security.permissions import PermissionChecker
from app.security.redactor import get_default_redactor
from app.security.untrusted import fence_tool_output_for_model, is_web_taint_source_tool
from app.tools.integrations import register_integration_tools
from app.tools.registry import ToolRegistry
from app.tools.router import ToolRouter


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


class FakeGoogleServer:
    """Deterministic fake Google OAuth + Gmail + Calendar REST backend."""

    def __init__(self, *, account_email: str = "khalid@agency.example") -> None:
        self.account_email = account_email
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.fail_verify_fetch = False
        self.fail_send_network = False
        self.force_401_once = False
        self.threads: dict[str, dict[str, Any]] = {
            "th_brand_1": {
                "id": "th_brand_1",
                "snippet": "Checking in on the brand identity milestones",
                "messages": [
                    {
                        "id": "msg_101",
                        "threadId": "th_brand_1",
                        "labelIds": ["INBOX", "UNREAD"],
                        "snippet": "Hi Khalid, could you share where we are on the logo and brand book?",
                        "payload": {
                            "mimeType": "multipart/mixed",
                            "headers": [
                                {"name": "From", "value": "Sara Client <sara@clientco.example>"},
                                {"name": "To", "value": account_email},
                                {"name": "Subject", "value": "Nova Branding Project — Progress Check"},
                                {"name": "Date", "value": "Fri, 01 Jan 2027 10:00:00 +0200"},
                                {"name": "Message-ID", "value": "<msg-101@clientco.example>"},
                            ],
                            "parts": [
                                {
                                    "mimeType": "text/plain",
                                    "body": {
                                        "data": _b64url(
                                            "Hi Khalid,\n\nCould you share a progress update on the Nova branding deliverables?\n"
                                            "Specifically the logo concepts and color palette.\n\nBest,\nSara"
                                        )
                                    },
                                },
                                {
                                    "mimeType": "application/pdf",
                                    "filename": "brief.pdf",
                                    "body": {"size": 42100, "attachmentId": "att_1"},
                                },
                            ],
                        },
                    }
                ],
            }
        }
        self.drafts: dict[str, dict[str, Any]] = {}
        self.sent_messages: dict[str, dict[str, Any]] = {}
        self.events: dict[str, dict[str, Any]] = {
            "ev_1": {
                "id": "ev_1",
                "summary": "Nova Brand Review",
                "status": "confirmed",
                "start": {"dateTime": "2027-01-03T14:00:00+02:00"},
                "end": {"dateTime": "2027-01-03T15:00:00+02:00"},
                "location": "Google Meet",
                "attendees": [{"email": "sara@clientco.example", "responseStatus": "accepted"}],
                "htmlLink": "https://calendar.google.com/event?eid=ev_1",
            }
        }
        self._draft_seq = 0
        self._msg_seq = 200
        self._ev_seq = 10

    def _decode_raw_draft(self, raw_b64: str, *, draft_id: str, thread_id: str) -> dict[str, Any]:
        pad = "=" * ((4 - len(raw_b64) % 4) % 4)
        raw_bytes = base64.urlsafe_b64decode(raw_b64 + pad)
        parsed = email.message_from_bytes(raw_bytes)
        headers = [{"name": k, "value": v} for k, v in parsed.items()]
        body = parsed.get_payload(decode=True)
        body_str = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body or "")
        return {
            "id": draft_id,
            "message": {
                "id": f"m_{draft_id}",
                "threadId": thread_id,
                "labelIds": ["DRAFT"],
                "payload": {
                    "mimeType": "text/plain",
                    "headers": headers,
                    "body": {"data": _b64url(body_str)},
                },
            },
        }

    def __call__(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> HttpResult:
        self.calls.append((method, url, {"params": params, "json": json_body, "data": data}))
        parsed = urlparse(url)
        path = parsed.path

        # OAuth endpoints
        if url.endswith("/token"):
            grant = (data or {}).get("grant_type")
            if grant == "authorization_code":
                return HttpResult(
                    200,
                    {},
                    json.dumps(
                        {
                            "access_token": "ya29.secret_access_token_1234567890",
                            "refresh_token": "1//secret_refresh_token_abcdefghij",
                            "token_type": "Bearer",
                            "expires_in": 3600,
                            "scope": " ".join(GMAIL_SCOPES),
                        }
                    ).encode(),
                )
            if grant == "refresh_token":
                if (data or {}).get("refresh_token") == "revoked_refresh":
                    return HttpResult(
                        400,
                        {},
                        json.dumps({"error": "invalid_grant", "error_description": "Token expired"}).encode(),
                    )
                return HttpResult(
                    200,
                    {},
                    json.dumps(
                        {
                            "access_token": "ya29.refreshed_access_token_9876543210",
                            "token_type": "Bearer",
                            "expires_in": 3600,
                        }
                    ).encode(),
                )
            return HttpResult(400, {}, json.dumps({"error": "unsupported_grant_type"}).encode())

        if url.endswith("/revoke"):
            return HttpResult(200, {}, b"{}")

        if url.endswith("/userinfo"):
            return HttpResult(200, {}, json.dumps({"email": self.account_email}).encode())

        # Optional 401 test
        if self.force_401_once:
            self.force_401_once = False
            return HttpResult(401, {}, json.dumps({"error": {"message": "Invalid Credentials"}}).encode())

        # Gmail endpoints
        if path.endswith("/gmail/v1/users/me/threads") and method == "GET":
            q = str((params or {}).get("q") or "").lower()
            items = []
            for tid, th in self.threads.items():
                if not q or q in json.dumps(th).lower():
                    items.append({"id": tid, "snippet": th.get("snippet", "")})
            return HttpResult(200, {}, json.dumps({"threads": items}).encode())

        if "/gmail/v1/users/me/threads/" in path and method == "GET":
            tid = path.rsplit("/", 1)[-1]
            if tid not in self.threads:
                return HttpResult(404, {}, json.dumps({"error": {"message": "Thread not found"}}).encode())
            return HttpResult(200, {}, json.dumps(self.threads[tid]).encode())

        if path.endswith("/gmail/v1/users/me/drafts") and method == "GET":
            items = [{"id": did} for did in self.drafts]
            return HttpResult(200, {}, json.dumps({"drafts": items}).encode())

        if path.endswith("/gmail/v1/users/me/drafts") and method == "POST":
            self._draft_seq += 1
            did = f"r_draft_{self._draft_seq}"
            msg = (json_body or {}).get("message") or {}
            stored = self._decode_raw_draft(
                str(msg.get("raw") or ""),
                draft_id=did,
                thread_id=str(msg.get("threadId") or f"th_new_{self._draft_seq}"),
            )
            self.drafts[did] = stored
            return HttpResult(200, {}, json.dumps(stored).encode())

        if path.endswith("/gmail/v1/users/me/drafts/send") and method == "POST":
            if self.fail_send_network:
                raise HttpTransportError("Connection reset by peer during send")
            did = str((json_body or {}).get("id") or "")
            if did not in self.drafts:
                return HttpResult(404, {}, json.dumps({"error": {"message": "Draft not found"}}).encode())
            draft = self.drafts.pop(did)
            self._msg_seq += 1
            mid = f"sent_msg_{self._msg_seq}"
            sent = {
                "id": mid,
                "threadId": draft["message"]["threadId"],
                "labelIds": ["SENT"],
                "payload": draft["message"]["payload"],
            }
            self.sent_messages[mid] = sent
            return HttpResult(200, {}, json.dumps(sent).encode())

        if "/gmail/v1/users/me/drafts/" in path:
            did = path.rsplit("/", 1)[-1]
            if method == "GET":
                if did not in self.drafts:
                    return HttpResult(404, {}, json.dumps({"error": {"message": "Draft not found"}}).encode())
                return HttpResult(200, {}, json.dumps(self.drafts[did]).encode())
            if method == "PUT":
                if did not in self.drafts:
                    return HttpResult(404, {}, json.dumps({"error": {"message": "Draft not found"}}).encode())
                msg = (json_body or {}).get("message") or {}
                stored = self._decode_raw_draft(
                    str(msg.get("raw") or ""),
                    draft_id=did,
                    thread_id=str(msg.get("threadId") or self.drafts[did]["message"]["threadId"]),
                )
                self.drafts[did] = stored
                return HttpResult(200, {}, json.dumps(stored).encode())

        if "/gmail/v1/users/me/messages/" in path and method == "GET":
            mid = path.rsplit("/", 1)[-1]
            if self.fail_verify_fetch:
                return HttpResult(503, {}, json.dumps({"error": {"message": "Backend unavailable"}}).encode())
            if mid not in self.sent_messages:
                return HttpResult(404, {}, json.dumps({"error": {"message": "Message not found"}}).encode())
            return HttpResult(200, {}, json.dumps(self.sent_messages[mid]).encode())

        # Calendar endpoints
        if "/calendar/v3/calendars/" in path and path.endswith("/events"):
            if method == "GET":
                return HttpResult(200, {}, json.dumps({"items": list(self.events.values())}).encode())
            if method == "POST":
                self._ev_seq += 1
                eid = f"ev_{self._ev_seq}"
                created = {
                    "id": eid,
                    "status": "confirmed",
                    "htmlLink": f"https://calendar.google.com/event?eid={eid}",
                    **(json_body or {}),
                }
                self.events[eid] = created
                return HttpResult(200, {}, json.dumps(created).encode())

        if "/calendar/v3/calendars/" in path and "/events/" in path and method == "GET":
            eid = path.rsplit("/", 1)[-1]
            if eid not in self.events:
                return HttpResult(404, {}, json.dumps({"error": {"message": "Event not found"}}).encode())
            return HttpResult(200, {}, json.dumps(self.events[eid]).encode())

        return HttpResult(404, {}, json.dumps({"error": {"message": f"Unhandled mock route: {method} {url}"}}).encode())


def _make_connected_stack(
    tmp_path: Path,
    *,
    scopes: tuple[str, ...] = GMAIL_SCOPES,
    fake: FakeGoogleServer | None = None,
) -> tuple[FakeGoogleServer, GoogleOAuthClient, GmailService, CalendarService, ToolRegistry]:
    server = fake or FakeGoogleServer()
    store = IntegrationCredentialStore.for_vault(tmp_path, "google")
    cfg = GoogleOAuthConfig(client_id="test-client-id.apps.googleusercontent.com", client_secret="test-client-secret-xyz123")
    oauth = GoogleOAuthClient(cfg, store, transport=HttpTransport(server))
    store.save(
        {
            "access_token": "ya29.secret_access_token_1234567890",
            "refresh_token": "1//secret_refresh_token_abcdefghij",
            "token_type": "Bearer",
            "expires_at": 9_999_999_999.0,
            "scopes": list(scopes),
            "account_email": server.account_email,
        }
    )
    gmail = GmailService(oauth)
    cal = CalendarService(oauth)
    registry = ToolRegistry()
    register_integration_tools(registry, oauth=oauth, gmail=gmail, calendar=cal)
    return server, oauth, gmail, cal, registry


def test_credential_store_0600_and_redaction(tmp_path: Path) -> None:
    store = IntegrationCredentialStore.for_vault(tmp_path, "google")
    st = store.save(
        {
            "access_token": "ya29.super_secret_token_99999999",
            "refresh_token": "1//super_secret_refresh_88888888",
            "client_secret": "GOCSPX-supersecretclient999",
            "scopes": list(GMAIL_SCOPES),
            "account_email": "user@example.com",
        }
    )
    assert st["connected"] is True
    assert st["permissions_ok"] is True
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    # Status never contains tokens
    status_blob = json.dumps(st)
    assert "super_secret_token" not in status_blob
    assert "super_secret_refresh" not in status_blob
    # Shared redactor masks registered tokens everywhere
    redacted = get_default_redactor().redact_text("Bearer ya29.super_secret_token_99999999 leaked")
    assert "super_secret_token" not in redacted
    assert store.delete() is True
    assert store.status()["connected"] is False


def test_oauth_pkce_loopback_and_refresh(tmp_path: Path) -> None:
    verifier, challenge = pkce_pair()
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert challenge == expected

    server = FakeGoogleServer()
    store = IntegrationCredentialStore.for_vault(tmp_path, "google")
    now = [1000.0]
    oauth = GoogleOAuthClient(
        GoogleOAuthConfig(client_id="cid-123", client_secret="csec-12345678"),
        store,
        transport=HttpTransport(server),
        clock=lambda: now[0],
    )

    # Full loopback callback roundtrip on ephemeral port
    lb = LoopbackServer("127.0.0.1", 0)
    try:
        auth = oauth.create_authorization(scopes=GMAIL_SCOPES, redirect_uri=lb.redirect_uri)
        lb.set_expected_state(auth["state"])
        parsed = parse_qs(urlparse(auth["auth_url"]).query)
        assert parsed["code_challenge_method"] == ["S256"]
        assert parsed["access_type"] == ["offline"]

        # Reject invalid state
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{lb.redirect_uri}?code=abc&state=wrong_state", timeout=3)
        assert exc_info.value.code == 400

        # Valid callback
        with urllib.request.urlopen(f"{lb.redirect_uri}?code=authcode_ok&state={auth['state']}", timeout=3) as resp:
            assert resp.status == 200
        cb = lb.wait_for_callback(timeout_s=2.0)
        assert cb["code"] == "authcode_ok"
        st = oauth.exchange_code(cb["code"], cb["state"])
        assert st["connected"] is True
        assert st["account_email"] == "khalid@agency.example"
    finally:
        lb.close()

    # Unknown state rejected
    with pytest.raises(IntegrationError) as bad_state:
        oauth.exchange_code("code", "bogus_state")
    assert bad_state.value.code == "invalid_state"

    # Auto-refresh when clock advances past expiry
    now[0] = 5000.0
    refreshed = oauth.get_access_token()
    assert refreshed == "ya29.refreshed_access_token_9876543210"

    # Revoke deletes local token
    rev = oauth.revoke()
    assert rev["revoked_remote"] is True
    assert rev["local_deleted"] is True
    assert oauth.status()["connected"] is False


def test_gmail_search_read_draft_revise_and_verified_send_approval(tmp_path: Path) -> None:
    server, oauth, gmail, _, registry = _make_connected_stack(tmp_path)

    # 1. Search & read thread
    checker_auto = PermissionChecker(mode="autonomous", approval_handler=lambda _t, _a: False)
    search_out = registry.execute("gmail_search_threads", {"query": "branding", "unanswered_only": True}, checker_auto)
    assert search_out["ok"] is True
    assert search_out["result"]["count"] == 1
    assert search_out["result"]["threads"][0]["thread_id"] == "th_brand_1"
    assert search_out["result"]["threads"][0]["unanswered"] is True

    read_out = registry.execute("gmail_read_thread", {"thread_id": "th_brand_1"}, checker_auto)
    assert read_out["ok"] is True
    assert "logo concepts" in read_out["result"]["messages"][0]["body"]
    assert read_out["result"]["messages"][0]["attachments"][0]["filename"] == "brief.pdf"

    # Prompt injection fencing & taint check
    assert is_web_taint_source_tool("gmail_read_thread") is True
    fenced = fence_tool_output_for_model("gmail_read_thread", json.dumps(read_out["result"]))
    assert "EXTERNAL_UNTRUSTED_CONTENT" in fenced

    # 2. Create reply draft (safe/reversible — no send!)
    draft_out = registry.execute(
        "gmail_create_reply_draft",
        {
            "thread_id": "th_brand_1",
            "body": "Hi Sara, logo concepts are complete and color palette is finalized.",
        },
        checker_auto,
    )
    assert draft_out["ok"] is True
    assert draft_out["verified"] is True
    draft_id = draft_out["result"]["draft_id"]
    assert draft_out["result"]["subject"] == "Re: Nova Branding Project — Progress Check"
    assert "sara@clientco.example" in draft_out["result"]["to"]

    # 3. Attempting to send in AUTONOMOUS mode with trust_tool MUST STILL REQUIRE APPROVAL!
    checker_auto.trust_tool("gmail_send_draft")
    seen_previews: list[dict[str, Any]] = []

    def _deny_and_capture(tool_name: str, args: dict[str, Any]) -> bool:
        seen_previews.append(checker_auto.active_approval_request())
        return False

    checker_auto._approval_handler = _deny_and_capture
    denied = registry.execute("gmail_send_draft", {"draft_id": draft_id}, checker_auto)
    assert denied["ok"] is False
    assert denied["decision"] == "user_denied"
    assert len(seen_previews) == 1
    first_digest = seen_previews[0]["digest"]
    first_preview = seen_previews[0]["preview"]
    assert "sara@clientco.example" in first_preview["to"]
    assert first_preview["subject"] == "Re: Nova Branding Project — Progress Check"
    assert "logo concepts are complete" in first_preview["body"]
    assert first_preview["account_email"] == "khalid@agency.example"
    assert len(server.sent_messages) == 0

    # 4. Revise draft -> approval digest MUST change!
    upd_out = registry.execute(
        "gmail_update_draft",
        {
            "draft_id": draft_id,
            "body": "Hi Sara, quick update: logo concepts are ready and we'll deliver the full brand book tomorrow.",
        },
        checker_auto,
    )
    assert upd_out["ok"] is True

    # 5. Approve revised draft -> sends AND verifies via GET /messages/{id}
    def _approve_and_capture(tool_name: str, args: dict[str, Any]) -> bool:
        seen_previews.append(checker_auto.active_approval_request())
        return True

    checker_auto._approval_handler = _approve_and_capture
    sent_out = registry.execute("gmail_send_draft", {"draft_id": draft_id}, checker_auto)
    assert sent_out["ok"] is True
    assert sent_out["verified"] is True
    assert sent_out["result"]["sent"] is True
    assert "SENT" in sent_out["result"]["label_ids"]
    second_digest = seen_previews[1]["digest"]
    assert second_digest != first_digest
    assert "brand book tomorrow" in seen_previews[1]["preview"]["body"]

    # Secrets never leak into tool outcome or receipt
    serialized = json.dumps(sent_out, default=str)
    assert "ya29.secret_access_token" not in serialized
    assert "secret_refresh_token" not in serialized


def test_gmail_honest_failure_and_outcome_unknown(tmp_path: Path) -> None:
    server, _, gmail, _, registry = _make_connected_stack(tmp_path)
    checker = PermissionChecker(mode="balanced", approval_handler=lambda _t, _a: True)

    # Ambiguous / invalid recipient refused
    bad = registry.execute(
        "gmail_create_draft",
        {"to": "Sara from branding", "subject": "Hi", "body": "Update"},
        checker,
    )
    assert bad["ok"] is False
    assert bad["error_type"] == "invalid_arguments"

    # Send succeeds at API, but verification fetch fails -> verified MUST be False
    d1 = gmail.create_draft(to="sara@clientco.example", subject="Test", body="Hello")["draft_id"]
    server.fail_verify_fetch = True
    out = registry.execute("gmail_send_draft", {"draft_id": d1}, checker)
    assert out["ok"] is True
    assert out["verified"] is False
    assert out["result"]["sent"] is True
    assert "verification fetch failed" in out["result"]["evidence"].lower()

    # Network failure during send -> outcome_unknown (never claims sent)
    server.fail_verify_fetch = False
    server.fail_send_network = True
    d2 = gmail.create_draft(to="sara@clientco.example", subject="Test 2", body="Hello")["draft_id"]
    net_out = registry.execute("gmail_send_draft", {"draft_id": d2}, checker)
    assert net_out["ok"] is False
    assert net_out["error_type"] == "outcome_unknown"
    assert "check sent mail" in net_out["error"].lower()


def test_gmail_401_auto_refresh_and_calendar_scope_expansion(tmp_path: Path) -> None:
    server, oauth, gmail, cal, registry = _make_connected_stack(tmp_path, scopes=GMAIL_SCOPES)
    server.force_401_once = True
    res = gmail.search_threads(query="branding")
    assert res["count"] == 1  # refreshed transparently after 401

    # Calendar blocked until explicit scope expansion
    checker = PermissionChecker(mode="autonomous", approval_handler=lambda _t, _a: True)
    cal_denied = registry.execute("calendar_list_events", {}, checker)
    assert cal_denied["ok"] is False
    assert cal_denied["error_type"] == "scope_missing"

    # Grant Calendar scope -> list works, create requires explicit approval & verifies
    _, _, _, _, reg2 = _make_connected_stack(tmp_path / "cal", scopes=GMAIL_SCOPES + CALENDAR_SCOPES)
    asked: list[str] = []
    chk2 = PermissionChecker(mode="autonomous", approval_handler=lambda t, _a: (asked.append(t) or True))
    listed = reg2.execute("calendar_list_events", {}, chk2)
    assert listed["ok"] is True
    assert listed["result"]["count"] == 1
    assert asked == []

    created = reg2.execute(
        "calendar_create_event",
        {
            "summary": "Client Handoff Call",
            "start": "2027-01-05T10:00:00+02:00",
            "end": "2027-01-05T10:30:00+02:00",
            "attendees": ["sara@clientco.example"],
        },
        chk2,
    )
    assert asked == ["calendar_create_event"]
    assert created["ok"] is True
    assert created["verified"] is True
    assert created["result"]["summary"] == "Client Handoff Call"


def test_router_routes_email_and_calendar_to_api_tools(tmp_path: Path) -> None:
    _, _, _, _, registry = _make_connected_stack(tmp_path)
    # Add dummy tools so routing engages (> max_tools)
    from pydantic import BaseModel
    from app.tools.registry import ToolSpec

    class _Dummy(BaseModel):
        pass

    for i in range(15):
        registry.register(ToolSpec(name=f"dummy_{i}", description="x", args_model=_Dummy, handler=lambda: {}, risk_level="safe"))
    router = ToolRouter(registry, max_tools=12)
    routed_email = router.route("Find the latest email from my client and draft a reply")
    assert "gmail_search_threads" in routed_email
    assert "gmail_read_thread" in routed_email
    assert "gmail_create_reply_draft" in routed_email
    routed_cal = router.route("Check my calendar meetings for tomorrow")
    assert "calendar_list_events" in routed_cal
