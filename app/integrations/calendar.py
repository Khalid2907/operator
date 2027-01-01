"""Google Calendar REST API v3 service (optional explicit scope expansion).

Uses the shared GoogleOAuthClient and HttpTransport without any Google SDK.
Calendar scope (`calendar.events`) is NOT requested by default during Gmail
connect; users opt in explicitly. Creating events requires approval and is
verified by re-fetching the created event by ID.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any
from urllib.parse import quote

from app.integrations.errors import HttpTransportError, IntegrationError
from app.integrations.google_oauth import CALENDAR_SCOPES, GoogleOAuthClient
from app.integrations.http import HttpResult

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"

_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
_FULL_CAL_SCOPE = "https://www.googleapis.com/auth/calendar"
_READ_CAL_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
_EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


def _validate_iso_datetime(value: str, *, field_name: str) -> str:
    raw = (value or "").strip()
    if not raw:
        raise IntegrationError("invalid_arguments", f"'{field_name}' ISO-8601 timestamp is required.")
    candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise IntegrationError(
            "invalid_arguments",
            f"Invalid ISO-8601 datetime for '{field_name}': {raw!r}.",
        ) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc).isoformat()
    return parsed.isoformat()


def _parse_event(item: dict[str, Any]) -> dict[str, Any]:
    start_obj = item.get("start") or {}
    end_obj = item.get("end") or {}
    attendees = [
        {
            "email": str(a.get("email") or ""),
            "response_status": str(a.get("responseStatus") or ""),
        }
        for a in (item.get("attendees") or [])
        if isinstance(a, dict) and a.get("email")
    ]
    return {
        "event_id": str(item.get("id") or ""),
        "summary": str(item.get("summary") or "(no title)"),
        "status": str(item.get("status") or ""),
        "start": str(start_obj.get("dateTime") or start_obj.get("date") or ""),
        "end": str(end_obj.get("dateTime") or end_obj.get("date") or ""),
        "location": str(item.get("location") or ""),
        "description": str(item.get("description") or ""),
        "attendees": attendees,
        "html_link": str(item.get("htmlLink") or ""),
    }


class CalendarService:
    """Verified Google Calendar REST v3 connector."""

    def __init__(
        self,
        oauth: GoogleOAuthClient,
        *,
        api_base: str = CALENDAR_API_BASE,
    ) -> None:
        self.oauth = oauth
        self.api_base = api_base.rstrip("/")

    def status(self) -> dict[str, Any]:
        st = self.oauth.status()
        scopes = set(st.get("scopes") or [])
        has_read = bool(scopes & {_EVENTS_SCOPE, _FULL_CAL_SCOPE, _READ_CAL_SCOPE})
        has_write = bool(scopes & {_EVENTS_SCOPE, _FULL_CAL_SCOPE})
        st["service"] = "calendar"
        st["required_scopes"] = list(CALENDAR_SCOPES)
        st["scopes_ready"] = bool(st.get("connected")) and has_write
        st["can_read"] = bool(st.get("connected")) and has_read
        st["can_create"] = bool(st.get("connected")) and has_write
        return st

    def _ensure_scopes(self, required_any_of: set[str], *, operation: str) -> None:
        st = self.oauth.status()
        if not st.get("connected"):
            raise IntegrationError(
                "not_connected",
                "Google Calendar is not connected. Connect Google with include_calendar=True.",
            )
        granted = set(st.get("scopes") or [])
        if not (granted & required_any_of):
            raise IntegrationError(
                "scope_missing",
                f"Calendar scope is not granted for {operation}. "
                f"Reconnect with include_calendar=True ({', '.join(CALENDAR_SCOPES)}).",
                details={"required": sorted(required_any_of), "granted": sorted(granted)},
            )

    def _api_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        is_side_effect_create: bool = False,
    ) -> dict[str, Any]:
        url = f"{self.api_base}/{path.lstrip('/')}"
        token = self.oauth.get_access_token()
        retried_auth = False
        while True:
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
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
                if is_side_effect_create:
                    raise IntegrationError(
                        "outcome_unknown",
                        f"Network error during calendar event creation ({exc.message}). "
                        "List events to verify before retrying.",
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
        msg = str(err_obj.get("message") or "") if isinstance(err_obj, dict) else str(err_obj or "")
        msg = msg or f"Calendar API returned HTTP {resp.status_code}."
        if resp.status_code == 401:
            raise IntegrationError("reauth_required", msg, status_code=401)
        if resp.status_code == 403:
            code = "scope_missing" if "scope" in msg.lower() or "insufficient" in msg.lower() else "api_error"
            raise IntegrationError(code, msg, status_code=403)
        if resp.status_code == 404:
            raise IntegrationError("not_found", msg, status_code=404)
        if resp.status_code == 429:
            raise IntegrationError("rate_limited", msg, status_code=429, retryable=True)
        raise IntegrationError("api_error", msg, status_code=resp.status_code, retryable=resp.status_code >= 500)

    def list_events(
        self,
        *,
        time_min: str = "",
        time_max: str = "",
        max_results: int = 15,
        query: str = "",
        calendar_id: str = "primary",
    ) -> dict[str, Any]:
        self._ensure_scopes({_EVENTS_SCOPE, _FULL_CAL_SCOPE, _READ_CAL_SCOPE}, operation="list_events")
        params: dict[str, Any] = {
            "maxResults": max(1, min(int(max_results), 50)),
            "singleEvents": "true",
            "orderBy": "startTime",
        }
        params["timeMin"] = (
            _validate_iso_datetime(time_min, field_name="time_min")
            if time_min.strip()
            else datetime.now(timezone.utc).isoformat()
        )
        if time_max.strip():
            params["timeMax"] = _validate_iso_datetime(time_max, field_name="time_max")
        if query.strip():
            params["q"] = query.strip()

        raw = self._api_request(
            "GET",
            f"calendars/{quote(calendar_id, safe='')}/events",
            params=params,
        )
        events = [_parse_event(e) for e in (raw.get("items") or []) if isinstance(e, dict)]
        return {
            "calendar_id": calendar_id,
            "count": len(events),
            "events": events,
            "verified": True,
            "evidence": f"Retrieved {len(events)} calendar event(s).",
        }

    def create_event(
        self,
        *,
        summary: str,
        start: str,
        end: str,
        description: str = "",
        location: str = "",
        attendees: list[str] | None = None,
        timezone_name: str = "",
        calendar_id: str = "primary",
    ) -> dict[str, Any]:
        self._ensure_scopes({_EVENTS_SCOPE, _FULL_CAL_SCOPE}, operation="create_event")
        title = (summary or "").strip()
        if not title:
            raise IntegrationError("invalid_arguments", "Event summary is required.")
        start_iso = _validate_iso_datetime(start, field_name="start")
        end_iso = _validate_iso_datetime(end, field_name="end")
        if datetime.fromisoformat(end_iso) <= datetime.fromisoformat(start_iso):
            raise IntegrationError("invalid_arguments", "Event end time must be after start time.")

        clean_attendees: list[dict[str, str]] = []
        for addr in attendees or []:
            em = addr.strip()
            if not _EMAIL_RE.match(em):
                raise IntegrationError("invalid_arguments", f"Invalid attendee email: {addr!r}.")
            clean_attendees.append({"email": em})

        start_body: dict[str, str] = {"dateTime": start_iso}
        end_body: dict[str, str] = {"dateTime": end_iso}
        if timezone_name.strip():
            start_body["timeZone"] = timezone_name.strip()
            end_body["timeZone"] = timezone_name.strip()

        body: dict[str, Any] = {"summary": title, "start": start_body, "end": end_body}
        if description.strip():
            body["description"] = description.strip()
        if location.strip():
            body["location"] = location.strip()
        if clean_attendees:
            body["attendees"] = clean_attendees

        created = self._api_request(
            "POST",
            f"calendars/{quote(calendar_id, safe='')}/events",
            json_body=body,
            is_side_effect_create=True,
        )
        event_id = str(created.get("id") or "")
        if not event_id:
            return {
                "created": False,
                "verified": False,
                "evidence": "Calendar API did not return an event id.",
            }

        verified = False
        evidence = ""
        parsed = _parse_event(created)
        try:
            fetched = self._api_request(
                "GET",
                f"calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
            )
            if str(fetched.get("id") or "") == event_id:
                parsed = _parse_event(fetched)
                verified = True
                evidence = f"Verified calendar event {event_id} ('{parsed['summary']}')."
            else:
                evidence = f"Calendar event {event_id} created, but re-fetch did not match."
        except IntegrationError as exc:
            evidence = f"Calendar event {event_id} created, but verification fetch failed ({exc.code})."

        return {
            **parsed,
            "created": True,
            "verified": verified,
            "evidence": evidence,
        }
