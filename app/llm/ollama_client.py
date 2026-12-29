from typing import Any

import requests


class OllamaClient:
    def __init__(
        self,
        model: str = "qwen3.5:4b",
        base_url: str = "http://localhost:11434",
        timeout: int = 120,
        keep_alive: str = "15m",
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.keep_alive = keep_alive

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
        except Exception:
            return False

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
            "keep_alive": self.keep_alive,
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
        images: list[str] | None = None,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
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
            raise ValueError("Ollama /api/embed response missing 'embeddings' list.")
        return embeddings
