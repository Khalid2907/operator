"""Owner-only credential store for integration OAuth tokens.

Tokens are written atomically to a JSON file inside the private vault with
permissions 0600 (parent directory 0700). Secrets are registered with the
shared redactor so they never leak into traces, logs, or tool events.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

from app.integrations.errors import IntegrationError
from app.security.redactor import get_default_redactor

_ALLOWED_FIELDS = frozenset(
    {
        "access_token",
        "refresh_token",
        "token_type",
        "expires_at",
        "scopes",
        "client_id",
        "client_secret",
        "account_email",
        "obtained_at",
        "updated_at",
    }
)


class IntegrationCredentialStore:
    """File-backed OAuth token store with owner-only permissions and redaction."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).expanduser().resolve()

    @classmethod
    def for_vault(cls, vault_root: Path | str, name: str = "google") -> IntegrationCredentialStore:
        return cls(Path(vault_root).expanduser().resolve() / "integrations" / f"{name}.json")

    # ── Persistence ───────────────────────────────────────────────────────

    def _ensure_dir(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass

    def _register_secrets(self, tokens: dict[str, Any]) -> None:
        redactor = get_default_redactor()
        for key in ("access_token", "refresh_token", "client_secret"):
            val = tokens.get(key)
            if isinstance(val, str) and val.strip():
                redactor.register_secret(val)

    def save(self, tokens: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(tokens, dict) or not tokens.get("access_token"):
            raise IntegrationError("credential_store_error", "Cannot save empty OAuth token payload.")
        clean: dict[str, Any] = {}
        for key in _ALLOWED_FIELDS:
            if key in tokens and tokens[key] is not None:
                clean[key] = tokens[key]
        clean["updated_at"] = time.time()
        if "scopes" in clean and isinstance(clean["scopes"], str):
            clean["scopes"] = clean["scopes"].split()
        self._ensure_dir()
        self._register_secrets(clean)
        payload = json.dumps(clean, indent=2, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".google_token_", suffix=".tmp", dir=str(self.path.parent))
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except Exception as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise IntegrationError(
                "credential_store_error", f"Failed to write credential store: {type(exc).__name__}"
            ) from exc
        return self.status()

    def load(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception as exc:
            raise IntegrationError(
                "credential_store_error",
                f"Credential store is unreadable or corrupt ({type(exc).__name__}).",
            ) from exc
        if not isinstance(data, dict) or not data.get("access_token"):
            raise IntegrationError("credential_store_error", "Credential store is missing a token payload.")
        # Harden permissions if they were loosened externally.
        self.harden()
        self._register_secrets(data)
        return data

    def delete(self) -> bool:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass
        return not self.path.exists()

    def harden(self) -> None:
        try:
            if self.path.exists():
                mode = stat.S_IMODE(self.path.stat().st_mode)
                if mode != 0o600:
                    os.chmod(self.path, 0o600)
            if self.path.parent.exists():
                pmode = stat.S_IMODE(self.path.parent.stat().st_mode)
                if pmode != 0o700:
                    os.chmod(self.path.parent, 0o700)
        except OSError:
            pass

    # ── Safe inspection (never returns tokens) ────────────────────────────

    def status(self, *, now: float | None = None) -> dict[str, Any]:
        """Return non-secret metadata about the stored credential."""
        exists = self.path.exists()
        out: dict[str, Any] = {
            "store_exists": exists,
            "connected": False,
            "store_path": str(self.path),
            "permissions_ok": None,
        }
        if not exists:
            return out
        try:
            mode = stat.S_IMODE(self.path.stat().st_mode)
            out["permissions_ok"] = mode == 0o600
            out["file_mode"] = oct(mode)
        except OSError:
            out["permissions_ok"] = False
        try:
            data = self.load()
        except IntegrationError as exc:
            out["error"] = exc.message
            return out
        if not data:
            return out
        scopes = data.get("scopes") or []
        if isinstance(scopes, str):
            scopes = scopes.split()
        expires_at = data.get("expires_at")
        ts = time.time() if now is None else now
        expired = None
        if isinstance(expires_at, (int, float)):
            expired = float(expires_at) <= ts
        out.update(
            {
                "connected": True,
                "has_refresh_token": bool(data.get("refresh_token")),
                "token_type": data.get("token_type") or "Bearer",
                "scopes": list(scopes),
                "expires_at": expires_at,
                "expired": expired,
                "account_email": data.get("account_email") or "",
                "updated_at": data.get("updated_at"),
            }
        )
        return out
