import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

_CHROMIUM_CANDIDATES = (
    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
    Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    Path("/Applications/Arc.app/Contents/MacOS/Arc"),
)


def find_chromium_binary() -> Path | None:
    for p in _CHROMIUM_CANDIDATES:
        if p.exists():
            return p
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LocalWebSocket:
    """Minimal RFC 6455 client for local 127.0.0.1 Chrome DevTools Protocol sockets."""

    def __init__(self, host: str, port: int, path: str, timeout: float = 15.0) -> None:
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))
        header = b""
        while b"\r\n\r\n" not in header:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed unexpectedly.")
            header += chunk
        head_str = header.split(b"\r\n\r\n", 1)[0].decode("latin1")
        if "101" not in head_str.splitlines()[0]:
            raise ConnectionError(f"WebSocket upgrade rejected: {head_str.splitlines()[0]}")
        expected_accept = base64.b64encode(
            hashlib.sha1((key + _WS_MAGIC).encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept not in head_str:
            raise ConnectionError("Invalid Sec-WebSocket-Accept header.")
        self._buf = bytearray(header.split(b"\r\n\r\n", 1)[1])

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("WebSocket connection closed.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask_key = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length)
            if masked:
                data = bytes(b ^ mask_key[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:
                raise ConnectionError("WebSocket closed by browser.")
            if opcode == 0x9:  # Ping -> send Pong
                self._send_pong(data)
                continue
            if opcode == 0xA:  # Pong
                continue
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def _send_pong(self, payload: bytes) -> None:
        mask = os.urandom(4)
        header = bytes([0x8A, 0x80 | len(payload)]) + mask
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(header + masked)

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass


class CDPBrowserSession:
    """Zero-dependency isolated Chrome/Brave session driven over local CDP (127.0.0.1).

    Uses a fresh temporary profile directory — NEVER accesses personal cookies,
    saved passwords, browsing history, or user Chrome profiles.
    """

    def __init__(self, *, headless: bool = True, binary: Path | None = None) -> None:
        self.binary = binary or find_chromium_binary()
        if self.binary is None:
            raise RuntimeError("No Chromium browser (Google Chrome / Brave / Edge) found in /Applications.")
        self.headless = headless
        self.port = _free_port()
        self._profile_dir = Path(tempfile.mkdtemp(prefix="rivo_cdp_profile_"))
        self._proc: subprocess.Popen[bytes] | None = None
        self._ws: _LocalWebSocket | None = None
        self._msg_id = 0

    def start(self) -> None:
        if self._ws is not None:
            return
        assert self.binary is not None
        cmd = [
            str(self.binary),
            f"--remote-debugging-port={self.port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={self._profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-sync",
            "--window-size=1280,800",
            "about:blank",
        ]
        if self.headless:
            cmd.insert(1, "--headless=new")

        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        ws_url = ""
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/json/list", timeout=1.5
                ) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                for t in targets:
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        ws_url = str(t["webSocketDebuggerUrl"])
                        break
                if ws_url:
                    break
            except Exception:
                time.sleep(0.2)

        if not ws_url:
            self.close()
            raise RuntimeError("Timed out waiting for Chrome DevTools Protocol endpoint.")

        # ws://127.0.0.1:<port>/devtools/page/...
        path = "/" + ws_url.split("://", 1)[1].split("/", 1)[1]
        self._ws = _LocalWebSocket("127.0.0.1", self.port, path, timeout=20.0)
        self.send("Page.enable")
        self.send("Runtime.enable")
        self.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1280, "height": 800, "deviceScaleFactor": 2, "mobile": False},
        )

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._ws is None:
            self.start()
        assert self._ws is not None
        self._msg_id += 1
        req_id = self._msg_id
        self._ws.send_text(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        while True:
            raw = self._ws.recv_text()
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})

    def wait_for_load(self, timeout: float = 12.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.evaluate("document.readyState")
            if state in {"interactive", "complete"}:
                time.sleep(0.25)
                return
            time.sleep(0.15)

    def navigate(self, url: str) -> dict[str, Any]:
        self.send("Page.navigate", {"url": url})
        self.wait_for_load(timeout=15.0)
        return {
            "url": str(self.evaluate("window.location.href") or url),
            "title": str(self.evaluate("document.title") or ""),
        }

    def evaluate(self, expression: str) -> Any:
        res = self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"Page JS exception: {res['exceptionDetails']}")
        return (res.get("result") or {}).get("value")

    def screenshot(self, target_path: Path, *, full_page: bool = False) -> Path:
        params: dict[str, Any] = {"format": "png"}
        if full_page:
            params["captureBeyondViewport"] = True
        res = self.send("Page.captureScreenshot", params)
        img_bytes = base64.b64decode(res["data"])
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(img_bytes)
        return target_path

    def list_tabs(self) -> list[dict[str, Any]]:
        if self._proc is None:
            return []
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/json/list", timeout=2.0
            ) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            return [
                {"index": i, "url": t.get("url", ""), "title": t.get("title", ""), "active": i == 0}
                for i, t in enumerate(targets)
                if t.get("type") == "page"
            ]
        except Exception:
            return []

    def close(self) -> None:
        if self._ws is not None:
            self._ws.close()
            self._ws = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=4)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        shutil.rmtree(self._profile_dir, ignore_errors=True)
