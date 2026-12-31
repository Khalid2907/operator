import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SWIFT_SOURCE = Path(__file__).resolve().parent / "native" / "rivo_computer.swift"
_DEFAULT_DEV_BIN = _PROJECT_ROOT / "data" / "bin" / "rivo-computer"


class NativeError(RuntimeError):
    """Raised when the native helper reports a failure (carries a machine-readable code)."""

    def __init__(self, message: str, code: str = "error", payload: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.payload = payload or {}


class NativeBackend(Protocol):
    def call(self, command: str, params: dict[str, Any] | None = None, *, timeout: float = 15.0) -> dict[str, Any]: ...


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _default_runner(cmd: list[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def resolve_helper_path() -> Path:
    """Locate the helper: env override (set by Rivo.app launcher) -> dev build in data/bin."""
    env = os.getenv("RIVO_COMPUTER_BIN")
    if env:
        return Path(env)
    return _DEFAULT_DEV_BIN


def build_helper(target: Path | None = None) -> Path:
    """Compile the Swift helper from source (only built-in Apple frameworks, no downloads)."""
    out = target or _DEFAULT_DEV_BIN
    out.parent.mkdir(parents=True, exist_ok=True)
    if shutil.which("swiftc") is None:
        raise NativeError("swiftc not found; install Xcode Command Line Tools.", code="toolchain_missing")
    proc = subprocess.run(
        [
            "swiftc", "-O", str(_SWIFT_SOURCE), "-o", str(out),
            "-framework", "AppKit", "-framework", "ApplicationServices",
            "-framework", "Vision", "-framework", "Carbon",
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if proc.returncode != 0:
        raise NativeError(f"Failed to compile rivo-computer: {proc.stderr[-800:]}", code="build_failed")
    return out


class NativeBridge:
    """Thin JSON-over-argv bridge to the `rivo-computer` Swift helper.

    The helper runs as a child of the Rivo process, so macOS attributes Accessibility and
    Screen Recording permissions to the responsible app (Rivo.app or the launching terminal).
    """

    def __init__(self, binary: Path | None = None, *, runner: Runner = _default_runner, auto_build: bool = True) -> None:
        self.binary = binary or resolve_helper_path()
        self._runner = runner
        self._auto_build = auto_build

    def ensure_available(self) -> Path:
        if self.binary.exists():
            return self.binary
        if not self._auto_build:
            raise NativeError(f"Native helper not found at {self.binary}.", code="helper_missing")
        return build_helper(self.binary)

    def call(self, command: str, params: dict[str, Any] | None = None, *, timeout: float = 15.0) -> dict[str, Any]:
        binary = self.ensure_available()
        cmd = [str(binary), command, json.dumps(params or {}, ensure_ascii=False)]
        try:
            proc = self._runner(cmd, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise NativeError(f"Native command '{command}' timed out after {timeout}s.", code="timeout") from exc
        raw = (proc.stdout or "").strip().splitlines()
        if not raw:
            raise NativeError(
                f"Native command '{command}' returned no output (exit {proc.returncode}): {proc.stderr.strip()[:300]}",
                code="no_output",
            )
        try:
            data = json.loads(raw[-1])
        except json.JSONDecodeError as exc:
            raise NativeError(f"Invalid JSON from native helper: {raw[-1][:200]}", code="bad_json") from exc
        if not data.get("ok", False):
            raise NativeError(str(data.get("error", "unknown native error")), code=str(data.get("error_code", "error")), payload=data)
        return data
