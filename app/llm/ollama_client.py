import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

import requests

from app.llm.profiles import InferenceMetrics

_logger = logging.getLogger(__name__)

# Qwen 3.5 occasionally leaks `/think` or `/no_think` directives into content or tool arguments.
_QWEN_THINK_TAG_RE = re.compile(r"(?:^|\s)/(?:no_)?think(?:\s|$)", re.IGNORECASE)


def _scrub_qwen_value(val: Any) -> Any:
    if isinstance(val, str):
        cleaned = _QWEN_THINK_TAG_RE.sub(" ", val).strip()
        return cleaned
    if isinstance(val, list):
        return [_scrub_qwen_value(v) for v in val]
    if isinstance(val, dict):
        return {k: _scrub_qwen_value(v) for k, v in val.items()}
    return val


def sanitize_ollama_message(message: dict[str, Any]) -> dict[str, Any]:
    """Scrub leaked Qwen `/think` tokens and normalize JSON-string tool arguments."""
    out = dict(message)
    if isinstance(out.get("content"), str) and ("/think" in out["content"].lower() or "/no_think" in out["content"].lower()):
        out["content"] = _QWEN_THINK_TAG_RE.sub(" ", out["content"]).strip()

    raw_calls = out.get("tool_calls")
    if isinstance(raw_calls, list) and raw_calls:
        cleaned_calls: list[dict[str, Any]] = []
        for call in raw_calls:
            if not isinstance(call, dict):
                continue
            fn = dict(call.get("function") or {})
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    parsed = json.loads(args)
                    args = parsed if isinstance(parsed, dict) else {}
                except json.JSONDecodeError:
                    args = {}
            if isinstance(args, dict):
                fn["arguments"] = _scrub_qwen_value(args)
            cleaned_calls.append({**call, "function": fn})
        out["tool_calls"] = cleaned_calls
    return out


class OllamaClient:
    def __init__(
        self,
        model: str = "qwen3.5:4b",
        base_url: str = "http://localhost:11434",
        timeout: int = 120,
        keep_alive: str = "15m",
        default_options: dict[str, Any] | None = None,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.keep_alive = keep_alive
        self.default_options: dict[str, Any] = dict(default_options or {})
        self.last_metrics: InferenceMetrics | None = None

    def warm_up(self) -> bool:
        """Ask Ollama to preload the model into RAM without generating tokens."""
        try:
            url = f"{self.base_url}/api/chat"
            response = requests.post(
                url,
                json={
                    "model": self.model,
                    "messages": [],
                    "keep_alive": self.keep_alive,
                },
                timeout=30,
            )
            return response.ok
        except requests.RequestException:
            return False

    def _record_metrics(self, data: dict[str, Any], total_ms: int) -> None:
        prompt_tok = int(data.get("prompt_eval_count") or 0)
        eval_tok = int(data.get("eval_count") or 0)
        prompt_ns = int(data.get("prompt_eval_duration") or 0)
        eval_ns = int(data.get("eval_duration") or 0)
        tps = round(eval_tok / (eval_ns / 1e9), 1) if eval_tok > 0 and eval_ns > 0 else 0.0
        self.last_metrics = InferenceMetrics(
            model=str(data.get("model") or self.model),
            prompt_tokens=prompt_tok,
            eval_tokens=eval_tok,
            prompt_eval_ms=int(prompt_ns / 1e6),
            eval_ms=int(eval_ns / 1e6),
            total_ms=total_ms,
            tokens_per_sec=tps,
        )

    def chat_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        options: dict[str, Any] | None = None,
        model: str | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Send a full message history (system/user/assistant/tool) to Ollama with metrics.

        Supports optional per-call model override (for ModelRouter) and incremental token
        streaming when `on_token` is provided and no JSON-schema `format` constraint is active.
        """
        url = f"{self.base_url}/api/chat"
        use_stream = on_token is not None and format is None

        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "stream": use_stream,
            "keep_alive": self.keep_alive,
        }
        if think is not None:
            payload["think"] = think
        if format is not None:
            payload["format"] = format
        if tools is not None:
            payload["tools"] = tools

        merged_options = {**self.default_options, **(options or {})}
        if merged_options:
            payload["options"] = merged_options

        started = time.perf_counter()
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = requests.post(
                    url,
                    json=payload,
                    timeout=self.timeout,
                    stream=use_stream,
                )
                # Self-heal transient Ollama 500 tool/XML/JSON parser glitches from local 4B models
                if response.status_code >= 500 and attempt < 2:
                    opts = dict(payload.get("options") or {})
                    opts["repeat_penalty"] = 1.0
                    opts["temperature"] = round(min(0.6, float(opts.get("temperature", 0.1)) + 0.15 * (attempt + 1)), 2)
                    payload["options"] = opts
                    time.sleep(0.25)
                    continue
                response.raise_for_status()

                if not use_stream:
                    data = response.json()
                    total_ms = int((time.perf_counter() - started) * 1000)
                    self._record_metrics(data, total_ms)
                    return sanitize_ollama_message(data["message"])

                # Streaming NDJSON assembly (collects text chunks + any streamed tool_calls)
                content_parts: list[str] = []
                tool_calls: list[dict[str, Any]] = []
                final_meta: dict[str, Any] = {}
                for raw_line in response.iter_lines(decode_unicode=True):
                    if not raw_line:
                        continue
                    chunk = json.loads(raw_line)
                    msg = chunk.get("message") or {}
                    piece = msg.get("content") or ""
                    if piece:
                        content_parts.append(piece)
                        if on_token is not None:
                            try:
                                on_token(piece)
                            except Exception as exc:
                                _logger.debug("on_token callback ignored error: %s", exc)
                    if msg.get("tool_calls"):
                        tool_calls.extend(msg["tool_calls"])
                    if chunk.get("done"):
                        final_meta = chunk
                total_ms = int((time.perf_counter() - started) * 1000)
                if final_meta:
                    self._record_metrics(final_meta, total_ms)
                assembled: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
                if tool_calls:
                    assembled["tool_calls"] = tool_calls
                return sanitize_ollama_message(assembled)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.4)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def chat(
        self,
        message: str,
        *,
        system_prompt: str | None = None,
        images: list[str] | None = None,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        options: dict[str, Any] | None = None,
    ) -> str:
        """Convenience wrapper for single-turn text or multimodal (vision) prompts."""
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        user_msg: dict[str, Any] = {"role": "user", "content": message}
        if images:
            user_msg["images"] = images
        messages.append(user_msg)

        reply = self.chat_messages(
            messages,
            think=think,
            format=format,
            tools=tools,
            options=options,
        )
        return reply.get("content", "")

    def embed(
        self,
        texts: list[str],
        *,
        model: str | None = None,
    ) -> list[list[float]]:
        """Generate vector embeddings via Ollama /api/embed."""
        url = f"{self.base_url}/api/embed"
        payload = {
            "model": model or self.model,
            "input": texts,
        }
        response = requests.post(url, json=payload, timeout=self.timeout)
        response.raise_for_status()
        data = response.json()
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list):
            raise TypeError("Ollama /api/embed response missing 'embeddings' list.")
        return embeddings
