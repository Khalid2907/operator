"""Google OAuth 2.0 desktop flow with PKCE, state validation, and loopback callback.

Implements the public "installed app" flow without any Google SDK:
- Authorization Code + PKCE (S256)
- cryptographically random ``state`` validated on callback
- loopback HTTP listener on 127.0.0.1 (dynamic port by default)
- token exchange / refresh / revoke over injectable HTTP transport
- token persistence via :class:`IntegrationCredentialStore` (vault 0600)

Live use requires the user's own Google Cloud OAuth "Desktop app" client id
(optionally client secret) configured via ``RIVO_GOOGLE_CLIENT_ID`` /
``RIVO_GOOGLE_CLIENT_SECRET``. Tests inject a fake HTTP transport and never
touch the network.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from app.integrations.credentials import IntegrationCredentialStore
from app.integrations.errors import IntegrationError
from app.integrations.http import HttpTransport

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"
USERINFO_URI = "https://openidconnect.googleapis.com/v1/userinfo"

# Minimum scopes: read mail + create/update/send drafts. No Gmail delete or full mailbox modify.
GMAIL_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
)
# Optional explicit scope expansion for Calendar (events list/create only).
CALENDAR_SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/calendar.events",)

_STATE_TTL_S = 600.0
_REFRESH_SKEW_S = 60.0


def pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) using S256."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_auth_url(
    config: GoogleOAuthConfig,
    *,
    state: str,
    code_challenge: str,
    scopes: tuple[str, ...],
    redirect_uri: str,
    access_type: str = "offline",
    prompt: str = "consent",
    login_hint: str = "",
) -> str:
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": config.client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": access_type,
        "prompt": prompt,
        "include_granted_scopes": "true",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{config.auth_uri}?{urlencode(params)}"


@dataclass(frozen=True)
class GoogleOAuthConfig:
    client_id: str = ""
    client_secret: str = ""
    auth_uri: str = AUTH_URI
    token_uri: str = TOKEN_URI
    revoke_uri: str = REVOKE_URI
    userinfo_uri: str = USERINFO_URI
    host: str = "127.0.0.1"
    port: int = 0
    redirect_uri: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.client_id.strip())

    @classmethod
    def from_env(cls) -> GoogleOAuthConfig:
        raw_port = os.getenv("RIVO_GOOGLE_OAUTH_PORT", "").strip()
        try:
            port = int(raw_port) if raw_port else 0
        except ValueError:
            port = 0
        return cls(
            client_id=os.getenv("RIVO_GOOGLE_CLIENT_ID", "").strip(),
            client_secret=os.getenv("RIVO_GOOGLE_CLIENT_SECRET", "").strip(),
            redirect_uri=os.getenv("RIVO_GOOGLE_REDIRECT_URI", "").strip(),
            port=port,
        )


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - stdlib API
        parsed = urlparse(self.path)
        server: Any = self.server
        if parsed.path != server.callback_path:
            self._respond(404, "Not found")
            return
        params = parse_qs(parsed.query)
        err = (params.get("error") or [""])[0]
        state = (params.get("state") or [""])[0]
        code = (params.get("code") or [""])[0]
        expected = getattr(server, "expected_state", "")
        if expected and state != expected:
            self._respond(400, "Invalid OAuth state. Return to Rivo and start the connection again.")
            return
        server.callbacks.put({"code": code, "state": state, "error": err})
        if err:
            self._respond(200, "Rivo authorization was not completed. You can close this tab.")
        else:
            self._respond(200, "Rivo is connected. You can close this tab and return to Rivo.")

    def _respond(self, status: int, message: str) -> None:
        body = (
            "<!doctype html><html><head><meta charset='utf-8'><title>Rivo</title></head>"
            f"<body style='font-family:-apple-system,system-ui,sans-serif;padding:32px'>"
            f"<h2>Rivo</h2><p>{message}</p></body></html>"
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - silence callback logs
        return


class LoopbackServer:
    """Single-purpose local OAuth callback listener on 127.0.0.1."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, *, callback_path: str = "/callback") -> None:
        self.host = host or "127.0.0.1"
        self.callback_path = callback_path
        try:
            self._server = ThreadingHTTPServer((self.host, int(port)), _CallbackHandler)
        except OSError as exc:
            raise IntegrationError(
                "port_in_use",
                f"Could not bind OAuth loopback listener on {self.host}:{port} ({exc}).",
                retryable=False,
            ) from exc
        self._server.daemon_threads = True
        self._server.callbacks = queue.Queue()  # type: ignore[attr-defined]
        self._server.expected_state = ""  # type: ignore[attr-defined]
        self._server.callback_path = self.callback_path  # type: ignore[attr-defined]
        self.port = int(self._server.server_address[1])
        self.redirect_uri = f"http://{self.host}:{self.port}{self.callback_path}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
            name="rivo-oauth-loopback",
        )
        self._thread.start()
        self._closed = False

    def set_expected_state(self, state: str) -> None:
        self._server.expected_state = state  # type: ignore[attr-defined]

    def wait_for_callback(self, *, timeout_s: float = 180.0) -> dict[str, str]:
        deadline = time.monotonic() + max(1.0, timeout_s)
        callbacks: queue.Queue[dict[str, str]] = self._server.callbacks  # type: ignore[attr-defined]
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise IntegrationError(
                    "callback_timeout",
                    "Timed out waiting for the Google OAuth callback. Run connect again.",
                    retryable=True,
                )
            try:
                return callbacks.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass
        try:
            self._thread.join(timeout=1.0)
        except Exception:
            pass


class GoogleOAuthClient:
    """OAuth client managing PKCE authorization, token refresh, and credential storage."""

    def __init__(
        self,
        config: GoogleOAuthConfig,
        store: IntegrationCredentialStore,
        *,
        transport: HttpTransport | None = None,
        clock: Any = time.time,
    ) -> None:
        self.config = config
        self.store = store
        self.transport = transport or HttpTransport()
        self._clock = clock
        self._lock = threading.RLock()
        self._pending: dict[str, dict[str, Any]] = {}
        self._callback: dict[str, Any] = {}
        self._server: LoopbackServer | None = None

    # ── Status ────────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        st = self.store.status(now=float(self._clock()))
        st["configured"] = self.config.configured
        st["client_id_present"] = self.config.configured
        if not self.config.configured:
            st["configure_instructions"] = (
                "Set RIVO_GOOGLE_CLIENT_ID (and RIVO_GOOGLE_CLIENT_SECRET if your Google Cloud "
                "Desktop OAuth client has one) to connect Gmail/Calendar."
            )
        with self._lock:
            if self._callback:
                st["authorization"] = dict(self._callback)
        return st

    def callback_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._callback)

    # ── Authorization / PKCE ──────────────────────────────────────────────

    def create_authorization(
        self,
        *,
        scopes: tuple[str, ...] | list[str] | None = None,
        redirect_uri: str | None = None,
        login_hint: str = "",
        code_verifier: str | None = None,
        state: str | None = None,
    ) -> dict[str, Any]:
        if not self.config.configured:
            raise IntegrationError(
                "not_configured",
                "Google OAuth client is not configured. Set RIVO_GOOGLE_CLIENT_ID first.",
            )
        target_redirect = (redirect_uri or self.config.redirect_uri or "").strip()
        if not target_redirect:
            raise IntegrationError(
                "invalid_arguments",
                "A loopback redirect_uri is required (start the loopback listener first).",
            )
        requested = tuple(dict.fromkeys(scopes or GMAIL_SCOPES))
        verifier, challenge = pkce_pair()
        if code_verifier:
            # Tests may supply a deterministic verifier; challenge must still match (S256).
            verifier = code_verifier
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(verifier.encode("ascii")).digest()
            ).rstrip(b"=").decode("ascii")
        st = state or secrets.token_urlsafe(24)
        now = float(self._clock())
        pending = {
            "state": st,
            "code_verifier": verifier,
            "redirect_uri": target_redirect,
            "scopes": requested,
            "created_at": now,
            "expires_at": now + _STATE_TTL_S,
        }
        with self._lock:
            self._pending[st] = pending
        auth_url = build_auth_url(
            self.config,
            state=st,
            code_challenge=challenge,
            scopes=requested,
            redirect_uri=target_redirect,
            login_hint=login_hint,
        )
        return {
            "auth_url": auth_url,
            "state": st,
            "redirect_uri": target_redirect,
            "scopes": list(requested),
            "expires_at": pending["expires_at"],
        }

    def start_background_authorization(
        self,
        *,
        scopes: tuple[str, ...] | list[str] | None = None,
        timeout_s: float = 300.0,
        login_hint: str = "",
    ) -> dict[str, Any]:
        """Start a loopback listener + background thread that exchanges the code on callback."""
        self._close_loopback()
        server = LoopbackServer(self.config.host, self.config.port)
        try:
            auth = self.create_authorization(
                scopes=scopes,
                redirect_uri=self.config.redirect_uri or server.redirect_uri,
                login_hint=login_hint,
            )
        except Exception:
            server.close()
            raise
        server.set_expected_state(auth["state"])
        requested = tuple(auth["scopes"])
        now = float(self._clock())
        with self._lock:
            self._server = server
            self._callback = {
                "status": "awaiting_callback",
                "state": auth["state"],
                "auth_url": auth["auth_url"],
                "redirect_uri": auth["redirect_uri"],
                "scopes": list(requested),
                "expires_at": now + timeout_s,
                "error": "",
            }

        def _complete() -> None:
            try:
                cb = server.wait_for_callback(timeout_s=timeout_s)
                if cb.get("error"):
                    raise IntegrationError("oauth_denied", f"Google authorization denied: {cb['error']}")
                if not cb.get("code"):
                    raise IntegrationError("oauth_denied", "Google callback did not include an authorization code.")
                self.exchange_code(cb["code"], cb["state"])
                with self._lock:
                    self._callback = {
                        "status": "connected",
                        "completed_at": float(self._clock()),
                        "error": "",
                    }
            except IntegrationError as exc:
                with self._lock:
                    self._callback = {
                        "status": "error",
                        "error_type": exc.code,
                        "error": exc.message,
                        "completed_at": float(self._clock()),
                    }
            except Exception as exc:  # defensive: never crash background thread silently
                with self._lock:
                    self._callback = {
                        "status": "error",
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "completed_at": float(self._clock()),
                    }
            finally:
                server.close()

        threading.Thread(target=_complete, daemon=True, name="rivo-oauth-complete").start()
        return {
            "status": "awaiting_callback",
            "auth_url": auth["auth_url"],
            "redirect_uri": auth["redirect_uri"],
            "state": auth["state"],
            "expires_at": auth["expires_at"],
            "scopes": list(requested),
            "instructions": (
                "Open auth_url in your browser, sign in with your Google account, approve the "
                "requested scopes, and return to Rivo. The loopback listener completes the "
                "token exchange automatically; check gmail_status afterwards."
            ),
        }

    def authorize_sync(
        self,
        *,
        scopes: tuple[str, ...] | list[str] | None = None,
        timeout_s: float = 180.0,
        open_browser: bool = False,
        login_hint: str = "",
        on_url: Any = None,
    ) -> dict[str, Any]:
        """Run the full loopback PKCE flow synchronously (CLI helper)."""
        self._close_loopback()
        server = LoopbackServer(self.config.host, self.config.port)
        try:
            auth = self.create_authorization(
                scopes=scopes,
                redirect_uri=self.config.redirect_uri or server.redirect_uri,
                login_hint=login_hint,
            )
            server.set_expected_state(auth["state"])
            if on_url is not None:
                on_url(auth["auth_url"])
            if open_browser:
                try:
                    webbrowser.open(auth["auth_url"])
                except Exception:
                    pass
            cb = server.wait_for_callback(timeout_s=timeout_s)
            if cb.get("error"):
                raise IntegrationError("oauth_denied", f"Google authorization denied: {cb['error']}")
            if not cb.get("code"):
                raise IntegrationError("oauth_denied", "Google callback did not include an authorization code.")
            self.exchange_code(cb["code"], cb["state"])
            return self.status()
        finally:
            server.close()

    def exchange_code(self, code: str, state: str) -> dict[str, Any]:
        now = float(self._clock())
        with self._lock:
            pending = self._pending.get(state)
        if pending is None:
            raise IntegrationError("invalid_state", "Unknown OAuth state; start the connection again.")
        if float(pending.get("expires_at", 0)) < now:
            with self._lock:
                self._pending.pop(state, None)
            raise IntegrationError("invalid_state", "OAuth authorization request expired; start again.")
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret or None,
            "redirect_uri": pending["redirect_uri"],
            "code_verifier": pending["code_verifier"],
        }
        token = self._token_request(form, failure_code="token_exchange_failed")
        access_token = str(token.get("access_token") or "")
        if not access_token:
            raise IntegrationError("token_exchange_failed", "Token response did not include an access_token.")
        existing = None
        try:
            existing = self.store.load()
        except IntegrationError:
            existing = None
        refresh_token = str(token.get("refresh_token") or (existing or {}).get("refresh_token") or "")
        scope_str = str(token.get("scope") or " ".join(pending["scopes"]))
        scopes = [s for s in scope_str.split() if s]
        expires_in = token.get("expires_in")
        expires_at = now + float(expires_in) if isinstance(expires_in, (int, float)) else None
        account_email = str((existing or {}).get("account_email") or "")
        try:
            info = self.fetch_userinfo(access_token)
            if info.get("email"):
                account_email = str(info["email"])
        except IntegrationError:
            pass
        stored = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": str(token.get("token_type") or "Bearer"),
            "expires_at": expires_at,
            "scopes": scopes,
            "account_email": account_email,
            "obtained_at": now,
        }
        self.store.save(stored)
        with self._lock:
            self._pending.pop(state, None)
        return self.status()

    def _token_request(self, form: dict[str, Any], *, failure_code: str) -> dict[str, Any]:
        resp = self.transport.post_form(self.config.token_uri, form)
        payload = resp.json() if isinstance(resp.json(), dict) else {}
        if not resp.ok or payload.get("error"):
            err = str(payload.get("error") or f"http_{resp.status_code}")
            desc = str(payload.get("error_description") or "")
            code = failure_code
            if err == "invalid_grant":
                code = "reauth_required" if failure_code == "token_refresh_failed" else failure_code
            raise IntegrationError(
                code,
                f"Google token request failed: {err}{(' - ' + desc) if desc else ''}",
                status_code=resp.status_code,
                retryable=resp.status_code >= 500 or resp.status_code == 429,
                details={"oauth_error": err},
            )
        return payload

    def fetch_userinfo(self, access_token: str) -> dict[str, Any]:
        resp = self.transport.get_json(
            self.config.userinfo_uri,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        if not resp.ok:
            raise IntegrationError(
                "api_error", f"Userinfo request failed (HTTP {resp.status_code}).", status_code=resp.status_code
            )
        data = resp.json()
        return data if isinstance(data, dict) else {}

    # ── Token use / refresh / revoke ──────────────────────────────────────

    def get_access_token(self, *, min_valid_seconds: float = _REFRESH_SKEW_S) -> str:
        data = self.store.load()
        if not data:
            raise IntegrationError(
                "not_connected", "Google account is not connected. Run gmail_connect first."
            )
        expires_at = data.get("expires_at")
        now = float(self._clock())
        if isinstance(expires_at, (int, float)) and float(expires_at) <= now + min_valid_seconds:
            return self.refresh_access_token()
        return str(data["access_token"])

    def refresh_access_token(self) -> str:
        data = self.store.load()
        if not data:
            raise IntegrationError("not_connected", "Google account is not connected.")
        refresh_token = str(data.get("refresh_token") or "")
        if not refresh_token:
            raise IntegrationError(
                "reauth_required",
                "Stored token has no refresh_token; reconnect the Google account.",
            )
        form = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret or None,
        }
        token = self._token_request(form, failure_code="token_refresh_failed")
        access_token = str(token.get("access_token") or "")
        if not access_token:
            raise IntegrationError("token_refresh_failed", "Refresh response did not include an access_token.")
        now = float(self._clock())
        expires_in = token.get("expires_in")
        updated = dict(data)
        updated["access_token"] = access_token
        if isinstance(expires_in, (int, float)):
            updated["expires_at"] = now + float(expires_in)
        if token.get("refresh_token"):
            updated["refresh_token"] = str(token["refresh_token"])
        if token.get("scope"):
            updated["scopes"] = str(token["scope"]).split()
        if token.get("token_type"):
            updated["token_type"] = str(token["token_type"])
        self.store.save(updated)
        return access_token

    def revoke(self) -> dict[str, Any]:
        """Revoke the remote token (best-effort) and always remove local credentials."""
        try:
            data = self.store.load()
        except IntegrationError as exc:
            self.store.delete()
            return {"revoked_remote": False, "local_deleted": True, "warning": exc.message}
        if not data:
            return {"revoked_remote": False, "local_deleted": True, "reason": "not_connected"}
        token = str(data.get("refresh_token") or data.get("access_token") or "")
        revoked = False
        warning = ""
        if token:
            try:
                resp = self.transport.post_form(self.config.revoke_uri, {"token": token})
                revoked = resp.ok
                if not resp.ok:
                    warning = f"Google revoke endpoint returned HTTP {resp.status_code}."
            except IntegrationError as exc:
                warning = f"Remote revoke failed: {exc.message}"
        self.store.delete()
        self._close_loopback()
        with self._lock:
            self._callback = {}
        result: dict[str, Any] = {"revoked_remote": revoked, "local_deleted": True}
        if warning:
            result["warning"] = warning
        return result

    def _close_loopback(self) -> None:
        with self._lock:
            server = self._server
            self._server = None
        if server is not None:
            server.close()


# ── CLI helper ────────────────────────────────────────────────────────────


def _cli() -> int:  # pragma: no cover - exercised manually with a real Google client
    import argparse

    from app.security.vault import PrivateVault

    parser = argparse.ArgumentParser(description="Rivo Google OAuth helper")
    sub = parser.add_subparsers(dest="command", required=True)
    login_p = sub.add_parser("login", help="Run the loopback OAuth flow")
    login_p.add_argument("--calendar", action="store_true", help="Also request Calendar event scope")
    login_p.add_argument("--no-browser", action="store_true", help="Print the URL instead of opening it")
    login_p.add_argument("--timeout", type=float, default=180.0)
    sub.add_parser("status", help="Show connection status (no secrets)")
    sub.add_parser("logout", help="Revoke and remove stored token")
    args = parser.parse_args()

    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:
        pass

    vault = PrivateVault()
    vault.ensure_initialized()
    store = IntegrationCredentialStore.for_vault(vault.root, "google")
    client = GoogleOAuthClient(GoogleOAuthConfig.from_env(), store)

    if args.command == "status":
        print(json.dumps(client.status(), indent=2))
        return 0
    if args.command == "logout":
        print(json.dumps(client.revoke(), indent=2))
        return 0
    scopes = tuple(dict.fromkeys(GMAIL_SCOPES + (CALENDAR_SCOPES if args.calendar else ())))
    try:
        status = client.authorize_sync(
            scopes=scopes,
            timeout_s=args.timeout,
            open_browser=not args.no_browser,
            on_url=lambda url: print("Open this URL in your browser:\n" + url + "\n"),
        )
    except IntegrationError as exc:
        print(json.dumps({"error": exc.to_dict()}, indent=2))
        return 1
    print(json.dumps(status, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_cli())
