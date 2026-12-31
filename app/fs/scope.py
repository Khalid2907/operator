"""Filesystem access scope: which directories Rivo may read/modify.

Security is enforced here in Python, never by the LLM:
- Only paths inside authorized roots are reachable.
- Sensitive locations (keys, keychains, browser profiles, Rivo's private vault…) are
  always denied even when they sit inside an authorized root.
- Symlinks are resolved before checking, so links cannot escape the scope.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path.home()

# Standard user folders the agent may work in by default (configurable via RIVO_FS_ROOTS).
DEFAULT_USER_ROOTS: tuple[str, ...] = ("~/Downloads", "~/Desktop", "~/Documents")

# Friendly aliases the model / user commonly say instead of a path.
FOLDER_ALIASES: dict[str, str] = {
    "downloads": "~/Downloads",
    "download": "~/Downloads",
    "downloads folder": "~/Downloads",
    "desktop": "~/Desktop",
    "documents": "~/Documents",
    "docs": "~/Documents",
    "التنزيلات": "~/Downloads",
    "الداونلودز": "~/Downloads",
    "داونلودز": "~/Downloads",
    "سطح المكتب": "~/Desktop",
    "المستندات": "~/Documents",
}

_SENSITIVE_PARTS: frozenset[str] = frozenset(
    {
        ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config/gh",
        ".rivo-private", "Keychains", "Cookies", "1Password", "Bitwarden",
        ".password-store", ".netrc",
    }
)
_SENSITIVE_PREFIXES: tuple[Path, ...] = (
    HOME / "Library" / "Keychains",
    HOME / "Library" / "Application Support" / "Google" / "Chrome",
    HOME / "Library" / "Application Support" / "Firefox",
    HOME / "Library" / "Safari",
    HOME / "Library" / "Cookies",
    HOME / "Library" / "Messages",
    HOME / "Library" / "Mail",
    HOME / ".rivo-private",
)
_SENSITIVE_NAME_HINTS: tuple[str, ...] = ("id_rsa", "id_ed25519", ".pem", ".p12", ".keychain", ".kdbx", ".env")


class ScopeError(PermissionError):
    """Raised when a path is outside the authorized scope or is sensitive."""


def _expand(raw: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(raw.strip())))


@dataclass
class FileScope:
    """Resolves user/model-provided paths against authorized roots."""

    workspace: Path
    extra_roots: list[Path] = field(default_factory=list)

    @classmethod
    def from_env(cls, workspace: Path) -> FileScope:
        raw = os.getenv("RIVO_FS_ROOTS")
        entries = [r for r in (raw.split(os.pathsep) if raw else DEFAULT_USER_ROOTS) if r.strip()]
        roots = [_expand(r) for r in entries]
        return cls(workspace=workspace, extra_roots=roots)

    @property
    def roots(self) -> list[Path]:
        out: list[Path] = []
        for r in [self.workspace, *self.extra_roots]:
            try:
                rr = r.resolve()
            except OSError:
                continue
            if rr not in out:
                out.append(rr)
        return out

    def is_sensitive(self, path: Path) -> bool:
        p = path.resolve()
        for prefix in _SENSITIVE_PREFIXES:
            try:
                if p.is_relative_to(prefix.resolve()):
                    return True
            except OSError:
                continue
        parts = set(p.parts)
        if parts & _SENSITIVE_PARTS:
            return True
        name = p.name.lower()
        return any(name.endswith(h) or name.startswith(h) for h in _SENSITIVE_NAME_HINTS)

    def resolve(self, user_path: str, *, must_exist: bool = False) -> Path:
        """Resolve a path (relative=workspace, '~/..', absolute, or alias like 'Downloads')."""
        raw = (user_path or ".").strip().strip('"').strip("'")
        alias = FOLDER_ALIASES.get(raw.lower().rstrip("/"))
        if alias:
            candidate = _expand(alias)
        else:
            expanded = _expand(raw)
            candidate = expanded if expanded.is_absolute() else self.workspace / expanded
        target = candidate.resolve()
        if not any(target == r or target.is_relative_to(r) for r in self.roots):
            allowed = ", ".join(str(r) for r in self.roots)
            raise ScopeError(f"Path '{user_path}' is outside the authorized folders ({allowed}).")
        if self.is_sensitive(target):
            raise ScopeError(f"Path '{user_path}' is a protected sensitive location.")
        if must_exist and not target.exists():
            raise FileNotFoundError(f"Not found: '{user_path}' (resolved to {target}).")
        return target

    def display(self, path: Path) -> str:
        """Human-friendly path: '~/Downloads/x' or workspace-relative."""
        p = path.resolve()
        ws = self.workspace.resolve()
        if p == ws or p.is_relative_to(ws):
            rel = str(p.relative_to(ws))
            return rel if rel != "." else "."
        try:
            return "~/" + str(p.relative_to(HOME.resolve()))
        except ValueError:
            return str(p)
