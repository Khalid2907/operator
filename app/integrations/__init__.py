"""Rivo external integrations (Google OAuth, Gmail, Calendar).

Everything in this package is:
- provider-REST based (stdlib HTTP + ``requests``), no Google SDK dependency,
- token-store first (owner-only vault file 0600; secrets registered with the redactor),
- honest about verification and failure (no fake "sent" or "verified" results).
"""

from app.integrations.calendar import CalendarService
from app.integrations.credentials import IntegrationCredentialStore
from app.integrations.errors import IntegrationError, IntegrationErrorCode
from app.integrations.gmail import GmailService
from app.integrations.google_oauth import (
    CALENDAR_SCOPES,
    GMAIL_SCOPES,
    GoogleOAuthClient,
    GoogleOAuthConfig,
)

__all__ = [
    "CALENDAR_SCOPES",
    "GMAIL_SCOPES",
    "CalendarService",
    "GmailService",
    "GoogleOAuthClient",
    "GoogleOAuthConfig",
    "IntegrationCredentialStore",
    "IntegrationError",
    "IntegrationErrorCode",
]
