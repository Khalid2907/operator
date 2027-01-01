"""Tool registrations for external integrations (Gmail first, optional Google Calendar)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.integrations.calendar import CalendarService
from app.integrations.errors import IntegrationError
from app.integrations.gmail import GmailService
from app.integrations.google_oauth import (
    CALENDAR_SCOPES,
    GMAIL_SCOPES,
    GoogleOAuthClient,
)
from app.tools.registry import ToolRegistry, ToolSpec


class _EmptyArgs(BaseModel):
    pass


class _GmailConnectArgs(BaseModel):
    include_calendar: bool = Field(
        default=False,
        description="Also request Google Calendar events scope (opt-in incremental authorization).",
    )
    login_hint: str = Field(default="", max_length=160, description="Optional Google email hint.")


class _GmailSearchArgs(BaseModel):
    query: str = Field(
        default="",
        max_length=300,
        description="Gmail search query (e.g. 'from:client@example.com', 'branding project', 'in:sent').",
    )
    max_results: int = Field(default=10, ge=1, le=25)
    unanswered_only: bool = Field(
        default=False,
        description="Return only threads where the latest message was not sent by the user.",
    )


class _GmailReadThreadArgs(BaseModel):
    thread_id: str = Field(..., min_length=1, max_length=120, description="Gmail thread ID.")
    max_messages: int = Field(default=20, ge=1, le=50)


class _GmailListDraftsArgs(BaseModel):
    max_results: int = Field(default=10, ge=1, le=25)


class _GmailCreateDraftArgs(BaseModel):
    to: str = Field(..., min_length=3, max_length=400, description="Explicit recipient email address(es).")
    subject: str = Field(..., min_length=1, max_length=300)
    body: str = Field(..., min_length=1, max_length=20000)
    cc: str = Field(default="", max_length=400)
    bcc: str = Field(default="", max_length=400)
    thread_id: str = Field(default="", max_length=120)


class _GmailCreateReplyDraftArgs(BaseModel):
    thread_id: str = Field(..., min_length=1, max_length=120, description="Gmail thread ID to reply to.")
    body: str = Field(..., min_length=1, max_length=20000, description="Plain-text reply body.")
    to: str = Field(default="", max_length=400, description="Optional recipient override; defaults to thread sender.")
    cc: str = Field(default="", max_length=400)
    bcc: str = Field(default="", max_length=400)
    subject: str = Field(default="", max_length=300, description="Optional subject override.")


class _GmailUpdateDraftArgs(BaseModel):
    draft_id: str = Field(..., min_length=1, max_length=120, description="Existing Gmail draft ID.")
    body: str | None = Field(default=None, max_length=20000)
    subject: str | None = Field(default=None, max_length=300)
    to: str | None = Field(default=None, max_length=400)
    cc: str | None = Field(default=None, max_length=400)
    bcc: str | None = Field(default=None, max_length=400)


class _GmailSendDraftArgs(BaseModel):
    draft_id: str = Field(..., min_length=1, max_length=120, description="Approved Gmail draft ID to send.")


class _CalendarListEventsArgs(BaseModel):
    time_min: str = Field(default="", max_length=64, description="ISO-8601 start bound (defaults to now UTC).")
    time_max: str = Field(default="", max_length=64, description="Optional ISO-8601 end bound.")
    max_results: int = Field(default=15, ge=1, le=50)
    query: str = Field(default="", max_length=200)


class _CalendarCreateEventArgs(BaseModel):
    summary: str = Field(..., min_length=1, max_length=300)
    start: str = Field(..., min_length=8, max_length=64, description="ISO-8601 start timestamp.")
    end: str = Field(..., min_length=8, max_length=64, description="ISO-8601 end timestamp.")
    description: str = Field(default="", max_length=4000)
    location: str = Field(default="", max_length=300)
    attendees: list[str] = Field(default_factory=list, description="Explicit attendee email addresses.")
    timezone: str = Field(default="", max_length=64)


def _wrap_error(exc: IntegrationError) -> RuntimeError:
    err = RuntimeError(exc.message)
    err.error_type = exc.code  # type: ignore[attr-defined]
    return err


def register_integration_tools(
    registry: ToolRegistry,
    *,
    oauth: GoogleOAuthClient,
    gmail: GmailService,
    calendar: CalendarService | None = None,
) -> dict[str, Any]:
    """Register Gmail and optional Google Calendar tools in ToolRegistry."""

    def gmail_status() -> dict[str, Any]:
        return gmail.status()

    def gmail_connect(include_calendar: bool = False, login_hint: str = "") -> dict[str, Any]:
        scopes = tuple(dict.fromkeys(GMAIL_SCOPES + (CALENDAR_SCOPES if include_calendar else ())))
        try:
            return oauth.start_background_authorization(scopes=scopes, login_hint=login_hint)
        except IntegrationError as exc:
            raise _wrap_error(exc) from exc

    def gmail_disconnect() -> dict[str, Any]:
        res = oauth.revoke()
        res["verified"] = bool(res.get("local_deleted"))
        res["evidence"] = (
            "Revoked Google token remotely and deleted local credential store."
            if res.get("revoked_remote")
            else "Deleted local Google credential store."
        )
        return res

    def gmail_search_threads(
        query: str = "",
        max_results: int = 10,
        unanswered_only: bool = False,
    ) -> dict[str, Any]:
        try:
            return gmail.search_threads(
                query=query,
                max_results=max_results,
                unanswered_only=unanswered_only,
            )
        except IntegrationError as exc:
            raise _wrap_error(exc) from exc

    def gmail_read_thread(thread_id: str, max_messages: int = 20) -> dict[str, Any]:
        try:
            return gmail.read_thread(thread_id=thread_id, max_messages=max_messages)
        except IntegrationError as exc:
            raise _wrap_error(exc) from exc

    def gmail_list_drafts(max_results: int = 10) -> dict[str, Any]:
        try:
            return gmail.list_drafts(max_results=max_results)
        except IntegrationError as exc:
            raise _wrap_error(exc) from exc

    def gmail_create_draft(
        to: str,
        subject: str,
        body: str,
        cc: str = "",
        bcc: str = "",
        thread_id: str = "",
    ) -> dict[str, Any]:
        try:
            return gmail.create_draft(
                to=to,
                subject=subject,
                body=body,
                cc=cc,
                bcc=bcc,
                thread_id=thread_id,
            )
        except IntegrationError as exc:
            raise _wrap_error(exc) from exc

    def gmail_create_reply_draft(
        thread_id: str,
        body: str,
        to: str = "",
        cc: str = "",
        bcc: str = "",
        subject: str = "",
    ) -> dict[str, Any]:
        try:
            return gmail.create_reply_draft(
                thread_id=thread_id,
                body=body,
                to=to,
                cc=cc,
                bcc=bcc,
                subject=subject,
            )
        except IntegrationError as exc:
            raise _wrap_error(exc) from exc

    def gmail_update_draft(
        draft_id: str,
        body: str | None = None,
        subject: str | None = None,
        to: str | None = None,
        cc: str | None = None,
        bcc: str | None = None,
    ) -> dict[str, Any]:
        try:
            return gmail.update_draft(
                draft_id=draft_id,
                body=body,
                subject=subject,
                to=to,
                cc=cc,
                bcc=bcc,
            )
        except IntegrationError as exc:
            raise _wrap_error(exc) from exc

    def _send_draft_preview(args: dict[str, Any]) -> dict[str, Any]:
        did = str(args.get("draft_id") or "").strip()
        try:
            return gmail.build_send_preview(did)
        except IntegrationError as exc:
            return {
                "action": "send email",
                "draft_id": did,
                "preview_error": exc.message,
            }

    def gmail_send_draft(draft_id: str) -> dict[str, Any]:
        try:
            return gmail.send_draft(draft_id=draft_id)
        except IntegrationError as exc:
            raise _wrap_error(exc) from exc

    registry.register(
        ToolSpec(
            name="gmail_status",
            description="Check Gmail OAuth configuration, connected account, granted scopes, and token status (never exposes secrets).",
            args_model=_EmptyArgs,
            handler=gmail_status,
            risk_level="safe",
            read_only=True,
            capabilities=("external_read",),
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_connect",
            description="Start local loopback Google OAuth PKCE authorization and return the browser consent URL.",
            args_model=_GmailConnectArgs,
            handler=gmail_connect,
            risk_level="safe",
            verification_required=False,
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_disconnect",
            description="Revoke and remove the stored Google OAuth credentials for this device.",
            args_model=_EmptyArgs,
            handler=gmail_disconnect,
            risk_level="approval_required",
            capabilities=("credential_access",),
            verification_required=True,
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_search_threads",
            description="Search Gmail threads by sender, subject, keywords, or in:sent, with unanswered detection.",
            args_model=_GmailSearchArgs,
            handler=gmail_search_threads,
            risk_level="safe",
            read_only=True,
            capabilities=("external_read",),
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_read_thread",
            description="Read all messages, headers, bodies, and attachment metadata in a Gmail thread.",
            args_model=_GmailReadThreadArgs,
            handler=gmail_read_thread,
            risk_level="safe",
            read_only=True,
            capabilities=("external_read",),
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_list_drafts",
            description="List existing Gmail drafts with recipient, subject, and body.",
            args_model=_GmailListDraftsArgs,
            handler=gmail_list_drafts,
            risk_level="safe",
            read_only=True,
            capabilities=("external_read",),
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_create_draft",
            description="Create a new Gmail draft (does NOT send). Requires explicit valid recipient email address(es).",
            args_model=_GmailCreateDraftArgs,
            handler=gmail_create_draft,
            risk_level="safe",
            verification_required=True,
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_create_reply_draft",
            description="Create a reply draft on an existing Gmail thread with proper In-Reply-To/References headers (does NOT send).",
            args_model=_GmailCreateReplyDraftArgs,
            handler=gmail_create_reply_draft,
            risk_level="safe",
            verification_required=True,
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_update_draft",
            description="Revise an existing Gmail draft's body, subject, or recipients (invalidates any previous send approval).",
            args_model=_GmailUpdateDraftArgs,
            handler=gmail_update_draft,
            risk_level="safe",
            verification_required=True,
        )
    )
    registry.register(
        ToolSpec(
            name="gmail_send_draft",
            description="Send an approved Gmail draft and verify its presence in Sent. ALWAYS requires explicit user approval with full preview.",
            args_model=_GmailSendDraftArgs,
            handler=gmail_send_draft,
            risk_level="approval_required",
            capabilities=("external_send",),
            verification_required=True,
            approval_preview=_send_draft_preview,
        )
    )

    if calendar is not None:
        def calendar_status() -> dict[str, Any]:
            return calendar.status()

        def calendar_list_events(
            time_min: str = "",
            time_max: str = "",
            max_results: int = 15,
            query: str = "",
        ) -> dict[str, Any]:
            try:
                return calendar.list_events(
                    time_min=time_min,
                    time_max=time_max,
                    max_results=max_results,
                    query=query,
                )
            except IntegrationError as exc:
                raise _wrap_error(exc) from exc

        def calendar_create_event(
            summary: str,
            start: str,
            end: str,
            description: str = "",
            location: str = "",
            attendees: list[str] | None = None,
            timezone: str = "",
        ) -> dict[str, Any]:
            try:
                return calendar.create_event(
                    summary=summary,
                    start=start,
                    end=end,
                    description=description,
                    location=location,
                    attendees=attendees,
                    timezone_name=timezone,
                )
            except IntegrationError as exc:
                raise _wrap_error(exc) from exc

        registry.register(
            ToolSpec(
                name="calendar_status",
                description="Check Google Calendar scope and connection status.",
                args_model=_EmptyArgs,
                handler=calendar_status,
                risk_level="safe",
                read_only=True,
                capabilities=("external_read",),
            )
        )
        registry.register(
            ToolSpec(
                name="calendar_list_events",
                description="List upcoming Google Calendar events within an optional time range.",
                args_model=_CalendarListEventsArgs,
                handler=calendar_list_events,
                risk_level="safe",
                read_only=True,
                capabilities=("external_read",),
            )
        )
        registry.register(
            ToolSpec(
                name="calendar_create_event",
                description="Create a Google Calendar event and verify by re-fetch. Always requires explicit user approval.",
                args_model=_CalendarCreateEventArgs,
                handler=calendar_create_event,
                risk_level="approval_required",
                capabilities=("external_submit",),
                verification_required=True,
            )
        )

    return {"oauth": oauth, "gmail": gmail, "calendar": calendar}
