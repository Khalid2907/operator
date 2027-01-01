"""Small injectable HTTP transport used by OAuth/Gmail/Calendar services."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.integrations.errors import HttpTransportError

Sender = Callable[..., "HttpResult | dict[str, Any] | tuple[int, Mapping[str, str], Any]"]


@dataclass
class HttpResult:
    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        if not self.body:
            return {}
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}


class HttpTransport:
    """Minimal HTTP client with an injectable sender for deterministic tests.

    The default sends via ``requests`` (already a required dependency). The
    ``sender`` receives the same keyword arguments and may return an
    :class:`HttpResult`, a dict-like JSON payload, or ``(status, headers, body)``.
    """

    def __init__(self, sender: Sender | None = None, *, timeout: float = 30.0) -> None:
        self._sender = sender
        self._timeout = timeout

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> HttpResult:
        if self._sender is not None:
            return self._coerce(
                self._sender(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json_body=json_body,
                    data=data,
                    timeout=timeout or self._timeout,
                )
            )
        try:
            import requests
        except Exception as exc:  # pragma: no cover - requests is a required dependency
            raise HttpTransportError(f"HTTP client unavailable: {exc}", retryable=False) from exc
        try:
            resp = requests.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                data=data,
                timeout=timeout or self._timeout,
            )
        except Exception as exc:
            tag = type(exc).__name__
            raise HttpTransportError(f"HTTP request failed ({tag}): {exc}", retryable=True) from exc
        return HttpResult(
            status_code=int(resp.status_code),
            headers={str(k): str(v) for k, v in dict(resp.headers).items()},
            body=resp.content or b"",
        )

    @staticmethod
    def _coerce(raw: Any) -> HttpResult:
        if isinstance(raw, HttpResult):
            return raw
        if isinstance(raw, tuple) and len(raw) == 3:
            status, headers, body = raw
            if isinstance(body, (dict, list)):
                body_bytes = json.dumps(body).encode("utf-8")
            elif isinstance(body, str):
                body_bytes = body.encode("utf-8")
            else:
                body_bytes = body or b""
            return HttpResult(
                status_code=int(status),
                headers={str(k): str(v) for k, v in dict(headers or {}).items()},
                body=body_bytes,
            )
        if isinstance(raw, str):
            return HttpResult(status_code=200, body=raw.encode("utf-8"))
        if isinstance(raw, (dict, list)):
            return HttpResult(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=json.dumps(raw).encode("utf-8"),
            )
        raise TypeError(f"Unsupported fake HTTP result: {type(raw)!r}")

    def get_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> HttpResult:
        return self.request("GET", url, headers=headers, params=params, timeout=timeout)

    def post_form(self, url: str, data: dict[str, Any], *, timeout: float | None = None) -> HttpResult:
        return self.request(
            "POST",
            url,
            data={k: v for k, v in data.items() if v is not None},
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            timeout=timeout,
        )
