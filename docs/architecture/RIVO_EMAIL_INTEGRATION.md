# RIVO Email & Calendar Integration Architecture

**Modules:** `app/integrations/credentials.py`, `app/integrations/errors.py`, `app/integrations/http.py`, `app/integrations/google_oauth.py`, `app/integrations/gmail.py`, `app/integrations/calendar.py`, `app/tools/integrations.py`  
**Tests:** `tests/test_integrations.py`, `tests/test_final_acceptance.py`

---

## 1. OAuth 2.0 PKCE & Credential Protection

Implemented directly over stdlib + `requests` (zero Google SDK dependency):
- **Authorization Code + PKCE (S256):** `GoogleOAuthClient` generates a 64-byte URL-safe `code_verifier`, SHA-256 `code_challenge`, and random `state` token (10-minute TTL).
- **Loopback listener:** `LoopbackServer` binds exclusively to `127.0.0.1` on an ephemeral port (or `RIVO_GOOGLE_OAUTH_PORT`), rejects invalid `state` with HTTP 400, exchanges the code, and shuts down immediately.
- **Minimum Scopes:**
  - Gmail default: `https://www.googleapis.com/auth/gmail.readonly` + `https://www.googleapis.com/auth/gmail.compose` (no delete or full mailbox modify scope).
  - Google Calendar (explicit opt-in): `https://www.googleapis.com/auth/calendar.events`.
- **Vault Token Store (`IntegrationCredentialStore`):** persists tokens atomically to `~/.rivo-private/integrations/google.json` with `0700` parent directory and `0600` file permissions, registers `access_token`, `refresh_token`, and `client_secret` with `SecretRedactor`, supports transparent 401 refresh-and-retry, and revokes + deletes locally on disconnect.

---

## 2. Gmail REST v1 Capabilities (`GmailService`)

| Tool | Risk / Capability | Behavior & Verification |
| --- | --- | --- |
| `gmail_status` | Safe (`read_only`) | Reports configured/connected/scopes/account/file permissions (never returns tokens) |
| `gmail_connect` | Safe | Starts loopback OAuth listener and returns browser consent URL + instructions |
| `gmail_disconnect` | Approval (`credential_access`) | Revokes remote token (best effort) and deletes local credential file |
| `gmail_search_threads` | Safe (`external_read`, tainted) | Searches threads, parses metadata headers (RFC 2047 UTF-8/Arabic decoded), flags `unanswered` threads |
| `gmail_read_thread` | Safe (`external_read`, tainted) | Reads full MIME messages (`text/plain` preferred, sanitized HTML fallback), attachment metadata |
| `gmail_list_drafts` | Safe (`external_read`) | Lists existing drafts with parsed headers & bodies |
| `gmail_create_draft` | Safe (verified) | Validates explicit email addresses (refuses ambiguous names), builds RFC 2822 draft (does NOT send) |
| `gmail_create_reply_draft` | Safe (verified) | Anchors reply to thread with `Re:`, `In-Reply-To`, `References`, returns structured preview |
| `gmail_update_draft` | Safe (verified) | Updates draft in-place; produces new content/preview -> invalidates any prior approval digest |
| `gmail_send_draft` | **Always Approval** (`external_send`) | Loads live draft preview (`to`, `cc`, `bcc`, `subject`, `body`, `attachments`, `account_email`), sends via `POST /drafts/send`, verifies presence in `SENT` via `GET /messages/{id}` |

---

## 3. Send Safety, Revision & Failure Honesty

- `gmail_send_draft` carries capability `"external_send"` (`ALWAYS_APPROVAL_CAPABILITIES`), so it **cannot** be auto-approved by `autonomous` mode or `trust_tool()`.
- Any edit (`gmail_update_draft`) alters the draft body/headers and therefore changes `action_digest`, invalidating prior approvals.
- If `GET /messages/{id}` verification fails after `POST /drafts/send`, `send_draft` returns `sent=True, verified=False` with exact failure evidence.
- If a network/transport error occurs during `POST /drafts/send`, `GmailService` raises `IntegrationError("outcome_unknown")` and `SideEffectLedger` blocks blind retries until Sent mail is checked.
- Incoming emails (`gmail_search_threads`, `gmail_read_thread`) are nonce-fenced (`EXTERNAL_UNTRUSTED_CONTENT`) and taint the turn so prompt injection in a client email cannot trigger unauthorized local actions.

---

## 4. Google Calendar (`CalendarService`)

- Requires explicit opt-in scope (`calendar.events`); returns `scope_missing` if only Gmail scopes are granted.
- `calendar_list_events` (read-only) lists upcoming events with ISO-8601 bounds.
- `calendar_create_event` (`external_submit`, always approval-gated) validates ISO-8601 start/end and attendee emails, creates the event, and verifies by re-fetching `GET /calendars/{id}/events/{event_id}`.
