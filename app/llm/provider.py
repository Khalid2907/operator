"""Provider-neutral model interface for Rivo.

Rivo's default and only required backend is local Ollama, but the orchestrator must
not hard-code ``isinstance(client, OllamaClient)`` decisions. This module provides a
small protocol plus an Ollama adapter. Legacy fake clients used by tests continue to
work through the existing ``chat_messages`` fallback path.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from app.llm.ollama_client import OllamaClient
from app.llm.profiles import InferenceProfile


@runtime_checkable
class ModelProvider(Protocol):
    """Minimal contract the agent runtime needs from any model backend."""

    model: str

    def capabilities(self) -> dict[str, bool]: ...

    def chat_with_profile(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        profile: InferenceProfile,
        model: str | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> dict[str, Any]: ...

    def last_metrics_dict(self) -> dict[str, Any] | None: ...


class OllamaProvider:
    """ModelProvider adapter over the existing OllamaClient (local Ollama HTTP API)."""

    def __init__(self, client: OllamaClient) -> None:
        self.client = client
        self.model = client.model

    def capabilities(self) -> dict[str, bool]:
        return {
            "tools": True,
            "streaming": True,
            "profiles": True,
            "vision": True,
            "metrics": True,
        }

    def chat_with_profile(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        profile: InferenceProfile,
        model: str | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        return self.client.chat_messages(
            messages,
            tools=tools if tools else None,
            think=profile.think,
            options=profile.to_ollama_options(),
            model=model or self.model,
            on_token=on_token,
        )

    def last_metrics_dict(self) -> dict[str, Any] | None:
        metrics = self.client.last_metrics
        return metrics.to_dict() if metrics is not None else None


def provider_for_client(
    client: Any,
    *,
    model_router: Any | None = None,
) -> ModelProvider | None:
    """Return a provider adapter when the client supports Ollama-style profiles.

    Plain test doubles that implement only ``chat_messages(messages, think=..., tools=...)``
    return None so the orchestrator keeps using the backwards-compatible call path.
    """
    if isinstance(client, OllamaClient):
        # Model selection is applied by the orchestrator through OllamaProvider's model argument.
        return OllamaProvider(client)
    if hasattr(client, "chat_with_profile") and hasattr(client, "capabilities"):
        return client
    return None
