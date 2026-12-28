from typing import Any

import requests


class OllamaClient:
    def __init__(
        self,
        model: str = "qwen3.5:4b",
        base_url: str = "http://localhost:11434",
        timeout: int = 120,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def chat_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Send a full message history (system/user/assistant/tool) to Ollama."""
        url = f"{self.base_url}/api/chat"

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
        }
        if think is not None:
            payload["think"] = think
        if format is not None:
            payload["format"] = format
        if tools is not None:
            payload["tools"] = tools

        response = requests.post(
            url,
            json=payload,
            timeout=self.timeout,
        )
        response.raise_for_status()

        data = response.json()
        return data["message"]

    def chat(
        self,
        message: str,
        *,
        system_prompt: str | None = None,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> str:
        """Convenience wrapper for single-turn text prompts."""
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": message})

        reply = self.chat_messages(
            messages,
            think=think,
            format=format,
            tools=tools,
        )
        return reply.get("content", "")
