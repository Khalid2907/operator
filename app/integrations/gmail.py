"""Gmail REST API v1 service built on GoogleOAuthClient + HttpTransport.

Design principles:
- Minimum scopes: gmail.readonly + gmail.compose (no delete / full mailbox modify).
- Pure stdlib MIME parsing & RFC 2822 composition (no Google SDK required).
- Strict recipient validation (never guess ambiguous addresses).
- Honest verification: send_draft always fetches the sent message metadata to
  verify transmission before returning ``verified=True``. Network failures during
  send raise ``IntegrationError("outcome_unknown", ...)`` so callers verify
  before retrying rather than double-sending.
"""

from __future__ import annotations

import base64
import html
import re
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from typing import Any
from urllib.parse import quote

from app.integrations.errors import HttpTransportError, IntegrationError
from app.integrations.google_oauth import GMAIL_SCOPES, GoogleOAuthClient
from app.integrations.http import HttpResult

GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"

_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
_FULL_SCOPE = "https://mail.google.com/"

_EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript)\b[^>]*>[\s\S]*?</\1>", re.IGNORECASE)
_BR_BLOCK_RE = re.compile(r"</?(?:br|p|div|li|tr|h[1-6])\b[^>]*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_NL_RE = re.compile(r"\n{3,}")


def _b64url_decode(data: str) -> bytes:
    raw = (data or "").strip()
    if not raw:
        return b""
    pad = "=" * ((4 - len(raw) % 4) % 4)
    return base64.urlsafe_b64decode(raw + pad)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def _html_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    cleaned = _SCRIPT_STYLE_RE.sub("", raw_html)
    cleaned = _BR_BLOCK_RE.sub("\n", cleaned)
    cleaned = _HTML_TAG_RE.sub("", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [line.strip() for line in cleaned.splitlines()]
    text = "\n".join(lines)
    return _MULTI_NL_RE.sub("\n\n", text).strip()


def _decode_rfc2047(value: str) -> str:
    raw = (value or "").strip()
    if not raw or "=?" not in raw:
        return raw
    try:
        return str(make_header(decode_header(raw))).strip()
    except Exception:
        return raw


def _headers_map(headers: list[dict[str, Any]] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in headers or []:
        name = str(item.get("name") or "").strip().lower()
        val = _decode_rfc2047(str(item.get("value") or ""))
        if name and name not in out:
            out[name] = val
    return out


def _validate_addresses(raw: str, *, field_name: str, allow_empty: bool = False) -> list[str]:
    clean = (raw or "").strip()
    if not clean:
        if allow_empty:
            return []
        raise IntegrationError(
            "invalid_arguments",
            f"Field '{field_name}' requires at least one valid email address.",
        )
    parsed = getaddresses([clean])
    valid: list[str] = []
    for display_name, addr in parsed:
        email_addr = addr.strip()
        if not email_addr or not _EMAIL_RE.match(email_addr):
            raise IntegrationError(
                "invalid_arguments",
                f"Invalid email address in '{field_name}': {raw!r}. "
                "Provide explicit email addresses (never guess from an ambiguous name).",
            )
        formatted = f"{display_name.strip()} <{email_addr}>" if display_name.strip() else email_addr
        valid.append(formatted)
    if not valid and not allow_empty:
        raise IntegrationError(
            "invalid_arguments",
            f"Field '{field_name}' requires at least one valid email address.",
        )
    return valid


def _extract_email_only(header_value: str) -> str:
    _, addr = parseaddr(header_value or "")
    addr = addr.strip()
    return addr if _EMAIL_RE.match(addr) else ""


def _parse_mime_payload(payload: dict[str, Any] | None) -> tuple[str, list[dict[str, Any]]]:
    """Extract clean plain-text body (falling back to sanitized HTML) and attachment metadata."""
    if not isinstance(payload, dict):
        return "", []
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []

    def _walk(part: dict[str, Any]) -> None:
        mime = str(part.get("mimeType") or "").lower()
        filename = str(part.get("filename") or "").strip()
        body = part.get("body") or {}
        if filename:
            attachments.append(
                {
                    "filename": filename,
                    "mime_type": mime or "application/octet-stream",
                    "size": int(body.get("size") or 0),
                    "attachment_id": str(body.get("attachmentId") or ""),
                }
            )
        data = body.get("data")
        if isinstance(data, str) and data:
            try:
                decoded = _b64url_decode(data).decode("utf-8", errors="replace")
            except Exception:
                decoded = ""
            if mime == "text/plain" and not filename:
                plain_parts.append(decoded.strip())
            elif mime == "text/html" and not filename:
                html_parts.append(decoded)
        for child in part.get("parts") or []:
            if isinstance(child, dict):
                _walk(child)

    _walk(payload)
    if plain_parts:
        return "\n\n".join(p for p in plain_parts if p).strip(), attachments
    if html_parts:
        return _html_to_text("\n".join(html_parts)), attachments
    return "", attachments


def _parse_message(msg: dict[str, Any], *, include_body: bool = True) -> dict[str, Any]:
    payload = msg.get("payload") or {}
    hdrs = _headers_map(payload.get("headers"))
    body_text = ""
    attachments: list[dict[str, Any]] = []
    if include_body:
        body_text, attachments = _parse_mime_payload(payload)
    return {
        "message_id": str(msg.get("id") or ""),
        "thread_id": str(msg.get("threadId") or ""),
        "label_ids": list(msg.get("labelIds") or []),
        "snippet": html.unescape(str(msg.get("snippet") or "")),
        "internal_date": msg.get("internalDate"),
        "from": hdrs.get("from", ""),
        "reply_to": hdrs.get("reply-to", ""),
        "to": hdrs.get("to", ""),
        "cc": hdrs.get("cc", ""),
        "bcc": hdrs.get("bcc", ""),
        "subject": hdrs.get("subject", ""),
        "date": hdrs.get("date", ""),
        "rfc_message_id": hdrs.get("message-id", ""),
        "references": hdrs.get("references", ""),
        "in_reply_to": hdrs.get("in-reply-to", ""),
        "body": body_text,
        "attachments": attachments,
    }


def _build_rfc2822(
    *,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    in_reply_to: str = "",
    references: str = "",
) -> str:
    em = EmailMessage()
    em["To"] = ", ".join(to)
    if cc:
        em["Cc"] = ", ".join(cc)
    if bcc:
        em["Bcc"] = ", ".join(bcc)
    em["Subject"] = subject
    if in_reply_to:
        em["In-Reply-To"] = in_reply_to
    if references:
        em["References"] = references
    em.set_content(body, subtype="plain", charset="utf-8")
    return _b64url_encode(em.as_bytes())


def _reply_subject(subject: str) -> str:
    clean = (subject or "").strip()
    if not clean:
        return "Re:"
    if clean.lower().startswith("re:"):
        return clean
    return f"Re: {clean}"


class GmailService:
    """Verified Gmail REST v1 connector using GoogleOAuthClient."""

    def __init__(
        self,
        oauth: GoogleOAuthClient,
        *,
        api_base: str = GMAIL_API_BASE,
    ) -> None:
        self.oauth = oauth
        self.api_base = api_base.rstrip("/")

    # ── Status & Scope Validation ─────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        st = self.oauth.status()
        scopes = set(st.get("scopes") or [])
        has_read = bool(scopes & {_READ_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE})
        has_compose = bool(scopes & {_COMPOSE_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE})
        st["service"] = "gmail"
        st["required_scopes"] = list(GMAIL_SCOPES)
        st["scopes_ready"] = bool(st.get("connected")) and has_read and has_compose
        st["can_read"] = bool(st.get("connected")) and has_read
        st["can_compose_and_send"] = bool(st.get("connected")) and has_compose
        return st

    def _ensure_scopes(self, required_any_of: set[str], *, operation: str) -> None:
        st = self.oauth.status()
        if not st.get("connected"):
            raise IntegrationError(
                "not_connected",
                "Gmail is not connected. Run gmail_connect first to authorize your Google account.",
            )
        granted = set(st.get("scopes") or [])
        if granted and not (granted & required_any_of):
            raise IntegrationError(
                "scope_missing",
                f"Gmail authorization is missing required scope for {operation}. "
                f"Reconnect with scopes: {', '.join(GMAIL_SCOPES)}.",
                details={"required": sorted(required_any_of), "granted": sorted(granted)},
            )

    def _account_email(self) -> str:
        return str(self.oauth.status().get("account_email") or "")

    # ── Authenticated REST helper ─────────────────────────────────────────

    def _api_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        is_side_effect_send: bool = False,
    ) -> dict[str, Any]:
        url = f"{self.api_base}/{path.lstrip('/')}"
        token = self.oauth.get_access_token()
        retried_auth = False

        while True:
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            }
            if json_body is not None:
                headers["Content-Type"] = "application/json"
            try:
                resp = self.oauth.transport.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json_body=json_body,
                )
            except HttpTransportError as exc:
                if is_side_effect_send:
                    raise IntegrationError(
                        "outcome_unknown",
                        f"Network error during Gmail send ({exc.message}). "
                        "Do not resend blindly; check Sent mail before retrying.",
                        retryable=False,
                    ) from exc
                raise

            if resp.status_code == 401 and not retried_auth:
                retried_auth = True
                token = self.oauth.refresh_access_token()
                continue
            return self._parse_response(resp)

    @staticmethod
    def _parse_response(resp: HttpResult) -> dict[str, Any]:
        data = resp.json()
        if resp.ok:
            return data if isinstance(data, dict) else {"data": data}
        err_obj = data.get("error") if isinstance(data, dict) else None
        msg = ""
        if isinstance(err_obj, dict):
            msg = str(err_obj.get("message") or "")
        elif isinstance(err_obj, str):
            msg = err_obj
        msg = msg or f"Gmail API returned HTTP {resp.status_code}."
        if resp.status_code == 401:
            raise IntegrationError("reauth_required", msg, status_code=401)
        if resp.status_code == 403:
            code = "scope_missing" if "scope" in msg.lower() or "insufficient" in msg.lower() else "api_error"
            raise IntegrationError(code, msg, status_code=403)
        if resp.status_code == 404:
            raise IntegrationError("not_found", msg, status_code=404)
        if resp.status_code == 429:
            raise IntegrationError("rate_limited", msg, status_code=429, retryable=True)
        raise IntegrationError(
            "api_error",
            msg,
            status_code=resp.status_code,
            retryable=resp.status_code >= 500,
        )

    # ── Read / Search ─────────────────────────────────────────────────────

    def search_threads(
        self,
        query: str = "",
        *,
        max_results: int = 10,
        include_spam_trash: bool = False,
        unanswered_only: bool = False,
    ) -> dict[str, Any]:
        self._ensure_scopes({_READ_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE}, operation="search_threads")
        limit = max(1, min(int(max_results), 25))
        params: dict[str, Any] = {"maxResults": limit}
        if query.strip():
            params["q"] = query.strip()
        if include_spam_trash:
            params["includeSpamTrash"] = "true"
        listing = self._api_request("GET", "threads", params=params)
        raw_threads = listing.get("threads") or []
        my_email = self._account_email().lower()

        threads: list[dict[str, Any]] = []
        for item in raw_threads[:limit]:
            tid = str(item.get("id") or "")
            if not tid:
                continue
            detail = self._api_request(
                "GET",
                f"threads/{quote(tid, safe='')}",
                params={
                    "format": "metadata",
                    "metadataHeaders": ["From", "To", "Cc", "Subject", "Date", "Message-ID"],
                },
            )
            msgs = [_parse_message(m, include_body=False) for m in (detail.get("messages") or [])]
            latest = msgs[-1] if msgs else {}
            latest_labels = set(latest.get("label_ids") or [])
            latest_from = _extract_email_only(str(latest.get("from") or "")).lower()
            is_unanswered = bool(latest) and ("SENT" not in latest_labels) and (
                not my_email or latest_from != my_email
            )
            if unanswered_only and not is_unanswered:
                continue
            threads.append(
                {
                    "thread_id": tid,
                    "subject": str(latest.get("subject") or (msgs[0].get("subject") if msgs else "") or ""),
                    "from": str(latest.get("from") or ""),
                    "to": str(latest.get("to") or ""),
                    "date": str(latest.get("date") or ""),
                    "snippet": html.unescape(str(item.get("snippet") or latest.get("snippet") or "")),
                    "message_count": len(msgs),
                    "unanswered": is_unanswered,
                    "label_ids": sorted(latest_labels),
                }
            )
        return {
            "query": query.strip(),
            "count": len(threads),
            "threads": threads,
            "account_email": self._account_email(),
            "verified": True,
            "evidence": f"Retrieved {len(threads)} thread(s) from Gmail API.",
        }

    def read_thread(self, thread_id: str, *, max_messages: int = 20) -> dict[str, Any]:
        self._ensure_scopes({_READ_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE}, operation="read_thread")
        tid = (thread_id or "").strip()
        if not tid:
            raise IntegrationError("invalid_arguments", "thread_id is required.")
        raw = self._api_request("GET", f"threads/{quote(tid, safe='')}", params={"format": "full"})
        all_msgs = [_parse_message(m, include_body=True) for m in (raw.get("messages") or [])]
        msgs = all_msgs[-max(1, min(int(max_messages), 50)) :]
        latest = msgs[-1] if msgs else {}
        my_email = self._account_email().lower()
        latest_labels = set(latest.get("label_ids") or [])
        latest_from = _extract_email_only(str(latest.get("from") or "")).lower()
        participants: list[str] = []
        for m in msgs:
            for field in ("from", "to", "cc"):
                val = str(m.get(field) or "").strip()
                if val and val not in participants:
                    participants.append(val)
        return {
            "thread_id": str(raw.get("id") or tid),
            "subject": str(latest.get("subject") or (msgs[0].get("subject") if msgs else "") or ""),
            "message_count": len(all_msgs),
            "participants": participants,
            "latest_from": str(latest.get("from") or ""),
            "latest_date": str(latest.get("date") or ""),
            "unanswered": bool(latest) and ("SENT" not in latest_labels) and (
                not my_email or latest_from != my_email
            ),
            "messages": msgs,
            "account_email": self._account_email(),
            "verified": True,
            "evidence": f"Read thread {tid} with {len(msgs)} message(s).",
        }

    def list_drafts(self, *, max_results: int = 10) -> dict[str, Any]:
        self._ensure_scopes({_READ_SCOPE, _COMPOSE_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE}, operation="list_drafts")
        limit = max(1, min(int(max_results), 25))
        listing = self._api_request("GET", "drafts", params={"maxResults": limit})
        drafts: list[dict[str, Any]] = []
        for item in (listing.get("drafts") or [])[:limit]:
            did = str(item.get("id") or "")
            if not did:
                continue
            drafts.append(self.get_draft(did))
        return {
            "count": len(drafts),
            "drafts": drafts,
            "account_email": self._account_email(),
            "verified": True,
            "evidence": f"Listed {len(drafts)} draft(s) from Gmail.",
        }

    def get_draft(self, draft_id: str) -> dict[str, Any]:
        self._ensure_scopes({_READ_SCOPE, _COMPOSE_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE}, operation="get_draft")
        did = (draft_id or "").strip()
        if not did:
            raise IntegrationError("invalid_arguments", "draft_id is required.")
        raw = self._api_request("GET", f"drafts/{quote(did, safe='')}", params={"format": "full"})
        parsed = _parse_message(raw.get("message") or {}, include_body=True)
        return {
            "draft_id": str(raw.get("id") or did),
            "message_id": parsed["message_id"],
            "thread_id": parsed["thread_id"],
            "to": parsed["to"],
            "cc": parsed["cc"],
            "bcc": parsed["bcc"],
            "subject": parsed["subject"],
            "body": parsed["body"],
            "in_reply_to": parsed["in_reply_to"],
            "references": parsed["references"],
            "attachments": parsed["attachments"],
            "account_email": self._account_email(),
        }

    # ── Draft Creation & Revision ─────────────────────────────────────────

    def create_draft(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        cc: str = "",
        bcc: str = "",
        thread_id: str = "",
        in_reply_to: str = "",
        references: str = "",
    ) -> dict[str, Any]:
        self._ensure_scopes({_COMPOSE_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE}, operation="create_draft")
        to_list = _validate_addresses(to, field_name="to")
        cc_list = _validate_addresses(cc, field_name="cc", allow_empty=True)
        bcc_list = _validate_addresses(bcc, field_name="bcc", allow_empty=True)
        subj = (subject or "").strip()
        if not subj:
            raise IntegrationError("invalid_arguments", "Email subject cannot be empty.")
        body_clean = (body or "").strip()
        if not body_clean:
            raise IntegrationError("invalid_arguments", "Email body cannot be empty.")

        raw_mime = _build_rfc2822(
            to=to_list,
            cc=cc_list,
            bcc=bcc_list,
            subject=subj,
            body=body_clean,
            in_reply_to=in_reply_to,
            references=references,
        )
        msg_obj: dict[str, Any] = {"raw": raw_mime}
        if thread_id.strip():
            msg_obj["threadId"] = thread_id.strip()

        created = self._api_request("POST", "drafts", json_body={"message": msg_obj})
        draft_id = str(created.get("id") or "")
        if not draft_id:
            raise IntegrationError("api_error", "Gmail did not return a draft id.")
        out_thread = str((created.get("message") or {}).get("threadId") or thread_id.strip())
        account = self._account_email()
        preview = self._build_preview_dict(
            draft_id=draft_id,
            thread_id=out_thread,
            to=", ".join(to_list),
            cc=", ".join(cc_list),
            bcc=", ".join(bcc_list),
            subject=subj,
            body=body_clean,
            attachments=[],
            account_email=account,
        )
        return {
            **preview,
            "verified": True,
            "evidence": f"Created Gmail draft {draft_id} (not sent; awaiting approval).",
            "preview": preview,
        }

    def create_reply_draft(
        self,
        *,
        thread_id: str,
        body: str,
        to: str = "",
        cc: str = "",
        bcc: str = "",
        subject: str = "",
    ) -> dict[str, Any]:
        """Create a reply draft anchored to an existing Gmail thread."""
        self._ensure_scopes({_COMPOSE_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE}, operation="create_reply_draft")
        thread = self.read_thread(thread_id)
        msgs = thread.get("messages") or []
        if not msgs:
            raise IntegrationError("not_found", f"Thread {thread_id} has no messages to reply to.")
        my_email = self._account_email().lower()
        # Pick the most recent message from someone other than the user when available.
        target_msg = msgs[-1]
        for m in reversed(msgs):
            sender = _extract_email_only(str(m.get("reply_to") or m.get("from") or "")).lower()
            if sender and sender != my_email:
                target_msg = m
                break
        resolved_to = to.strip() or str(target_msg.get("reply_to") or target_msg.get("from") or "").strip()
        resolved_subject = subject.strip() or _reply_subject(str(target_msg.get("subject") or thread.get("subject") or ""))
        in_reply_to = str(target_msg.get("rfc_message_id") or "").strip()
        prior_refs = str(target_msg.get("references") or "").strip()
        refs = f"{prior_refs} {in_reply_to}".strip() if in_reply_to and in_reply_to not in prior_refs else (prior_refs or in_reply_to)
        return self.create_draft(
            to=resolved_to,
            cc=cc,
            bcc=bcc,
            subject=resolved_subject,
            body=body,
            thread_id=thread["thread_id"],
            in_reply_to=in_reply_to,
            references=refs,
        )

    def update_draft(
        self,
        *,
        draft_id: str,
        body: str | None = None,
        subject: str | None = None,
        to: str | None = None,
        cc: str | None = None,
        bcc: str | None = None,
    ) -> dict[str, Any]:
        """Revise an existing draft in-place; changes invalidate any previous approval digest."""
        self._ensure_scopes({_COMPOSE_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE}, operation="update_draft")
        existing = self.get_draft(draft_id)
        next_to = _validate_addresses(existing["to"] if to is None else to, field_name="to")
        next_cc = _validate_addresses(existing["cc"] if cc is None else cc, field_name="cc", allow_empty=True)
        next_bcc = _validate_addresses(existing["bcc"] if bcc is None else bcc, field_name="bcc", allow_empty=True)
        next_subject = (existing["subject"] if subject is None else subject).strip()
        next_body = (existing["body"] if body is None else body).strip()
        if not next_subject:
            raise IntegrationError("invalid_arguments", "Email subject cannot be empty.")
        if not next_body:
            raise IntegrationError("invalid_arguments", "Email body cannot be empty.")

        raw_mime = _build_rfc2822(
            to=next_to,
            cc=next_cc,
            bcc=next_bcc,
            subject=next_subject,
            body=next_body,
            in_reply_to=existing.get("in_reply_to", ""),
            references=existing.get("references", ""),
        )
        msg_obj: dict[str, Any] = {"raw": raw_mime}
        if existing.get("thread_id"):
            msg_obj["threadId"] = existing["thread_id"]
        updated = self._api_request(
            "PUT",
            f"drafts/{quote(draft_id.strip(), safe='')}",
            json_body={"id": draft_id.strip(), "message": msg_obj},
        )
        out_id = str(updated.get("id") or draft_id.strip())
        out_thread = str((updated.get("message") or {}).get("threadId") or existing.get("thread_id") or "")
        account = self._account_email()
        preview = self._build_preview_dict(
            draft_id=out_id,
            thread_id=out_thread,
            to=", ".join(next_to),
            cc=", ".join(next_cc),
            bcc=", ".join(next_bcc),
            subject=next_subject,
            body=next_body,
            attachments=existing.get("attachments") or [],
            account_email=account,
        )
        return {
            **preview,
            "verified": True,
            "evidence": f"Updated Gmail draft {out_id} (prior approvals invalidated; ready for review).",
            "preview": preview,
        }

    # ── Verified Send ─────────────────────────────────────────────────────

    def build_send_preview(self, draft_id: str) -> dict[str, Any]:
        """Load the real draft from Gmail so approval UI/voice shows exact recipient/subject/body."""
        draft = self.get_draft(draft_id)
        return self._build_preview_dict(
            draft_id=draft["draft_id"],
            thread_id=draft["thread_id"],
            to=draft["to"],
            cc=draft["cc"],
            bcc=draft["bcc"],
            subject=draft["subject"],
            body=draft["body"],
            attachments=draft["attachments"],
            account_email=draft["account_email"],
        )

    def send_draft(self, draft_id: str) -> dict[str, Any]:
        """Send an approved draft and verify presence in Sent via message metadata fetch."""
        self._ensure_scopes({_COMPOSE_SCOPE, _MODIFY_SCOPE, _FULL_SCOPE}, operation="send_draft")
        did = (draft_id or "").strip()
        if not did:
            raise IntegrationError("invalid_arguments", "draft_id is required.")

        # Fetch the exact draft before sending so recipient validity & metadata are guaranteed.
        draft = self.get_draft(did)
        _validate_addresses(draft["to"], field_name="to")

        sent_resp = self._api_request(
            "POST",
            "drafts/send",
            json_body={"id": did},
            is_side_effect_send=True,
        )
        message_id = str(sent_resp.get("id") or "")
        thread_id = str(sent_resp.get("threadId") or draft.get("thread_id") or "")
        if not message_id:
            return {
                "sent": False,
                "verified": False,
                "draft_id": did,
                "evidence": "Gmail drafts/send response did not contain a message id.",
            }

        # Verify transmission by fetching the sent message record from Gmail.
        verified = False
        label_ids = list(sent_resp.get("labelIds") or [])
        evidence = ""
        try:
            verify_msg = self._api_request(
                "GET",
                f"messages/{quote(message_id, safe='')}",
                params={"format": "metadata", "metadataHeaders": ["To", "Subject", "Date"]},
            )
            fetched_id = str(verify_msg.get("id") or "")
            fetched_labels = list(verify_msg.get("labelIds") or [])
            if fetched_labels:
                label_ids = fetched_labels
            if fetched_id == message_id and ("SENT" in set(label_ids)):
                verified = True
                evidence = f"Verified message {message_id} in Gmail SENT (thread {thread_id})."
            else:
                evidence = (
                    f"Message {message_id} fetched after send, but SENT label not confirmed "
                    f"(labels={label_ids})."
                )
        except IntegrationError as exc:
            evidence = (
                f"Gmail returned message_id={message_id} on send, but verification fetch failed "
                f"({exc.code}: {exc.message})."
            )

        return {
            "sent": True,
            "verified": verified,
            "message_id": message_id,
            "thread_id": thread_id,
            "draft_id": did,
            "label_ids": label_ids,
            "to": draft["to"],
            "cc": draft["cc"],
            "bcc": draft["bcc"],
            "subject": draft["subject"],
            "attachments": draft["attachments"],
            "account_email": draft["account_email"],
            "evidence": evidence,
        }

    @staticmethod
    def _build_preview_dict(
        *,
        draft_id: str,
        thread_id: str,
        to: str,
        cc: str,
        bcc: str,
        subject: str,
        body: str,
        attachments: list[dict[str, Any]],
        account_email: str,
    ) -> dict[str, Any]:
        return {
            "action": "send email",
            "draft_id": draft_id,
            "thread_id": thread_id,
            "account_email": account_email,
            "to": to,
            "cc": cc,
            "bcc": bcc,
            "subject": subject,
            "body": body,
            "attachments": [
                {"filename": a.get("filename", ""), "size": a.get("size", 0)}
                for a in attachments
            ],
        }
