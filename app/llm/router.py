"""RAM-aware local Ollama model router for 16 GB Apple Silicon machines.

Avoids blindly swapping 8-9 GB models on every turn (which stalls Ollama for 5-15s
and triggers memory pressure on 16 GB unified memory), while allowing specialized
models for coding, complex planning, lightweight Q&A, or vision when installed
and enabled.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Literal

import requests

RoutingMode = Literal["pinned", "auto"]
TaskRole = Literal["fast", "tool_call", "planning", "coding", "vision", "recovery"]

_CODING_HINTS = re.compile(
    r"\b(?:python|javascript|typescript|swift|rust|sql|refactor|debug|traceback|stack\s*trace|"
    r"algorithm|function|class|regex|pytest|unittest|code|script|dockerfile|api\s+endpoint)\b",
    re.IGNORECASE,
)
_LIGHTWEIGHT_CHAT_HINTS = re.compile(
    r"^(?:hi|hello|hey|thanks|thank you|ok|okay|what is \d|who are you|good morning|ازيك|اهلا|شكرا)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ModelChoice:
    model: str
    role: TaskRole
    reason: str


class ModelRouter:
    """Selects the optimal installed local Ollama model per task role."""

    def __init__(
        self,
        primary_model: str = "qwen3.5:4b",
        *,
        base_url: str = "http://localhost:11434",
        mode: RoutingMode | None = None,
        installed_models: list[str] | None = None,
    ) -> None:
        self.primary_model = primary_model
        self.base_url = base_url.rstrip("/")
        env_mode = os.getenv("RIVO_MODEL_ROUTING", "pinned").strip().lower()
        self.mode: RoutingMode = mode if mode is not None else ("auto" if env_mode == "auto" else "pinned")
        self._installed: list[str] | None = list(installed_models) if installed_models is not None else None
        self.last_choice: ModelChoice = ModelChoice(primary_model, "tool_call", "primary default")

    def refresh_installed(self) -> list[str]:
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=3)
            if resp.ok:
                names = [str(m.get("name", "")) for m in resp.json().get("models", []) if m.get("name")]
                self._installed = names
                return names
        except Exception:
            pass
        if self._installed is None:
            self._installed = [self.primary_model]
        return list(self._installed)

    @property
    def installed_models(self) -> list[str]:
        if self._installed is None:
            return self.refresh_installed()
        return list(self._installed)

    def _pick_first_installed(self, candidates: tuple[str, ...]) -> str | None:
        avail = set(self.installed_models)
        for c in candidates:
            if c in avail:
                return c
        return None

    def classify_goal_role(self, goal: str, *, has_tools: bool = True, has_images: bool = False) -> TaskRole:
        if has_images:
            return "vision"
        clean = goal.strip()
        if not has_tools and len(clean.split()) <= 10 and _LIGHTWEIGHT_CHAT_HINTS.match(clean):
            return "fast"
        if not has_tools and _CODING_HINTS.search(clean) and len(clean.split()) >= 10:
            return "coding"
        return "tool_call"

    def select(
        self,
        role: TaskRole,
        *,
        goal: str = "",
        tools_attached: bool = True,
    ) -> ModelChoice:
        if self.mode == "pinned":
            choice = ModelChoice(self.primary_model, role, "pinned to configured primary model")
            self.last_choice = choice
            return choice

        # Auto routing (empirically validated in docs/benchmarks/model_benchmark.json on M5 16 GB):
        # - qwen3.5:2b (3.2 GB): 4/4, fastest for lightweight replies (113ms)
        # - qwen3.5:4b / rivo-personal (4.0 GB): 4/4, optimal resident tool-calling balance
        # - qwen3.5:9b (7.6 GB): 4/4, stronger complex planning/coding/recovery (2.1s coding)
        # - deepseek-coder-v2 (8.9 GB): scored 2/4 (no native Ollama tool calls, 18.7s cold reply) -> avoided!
        if role == "coding" and not tools_attached:
            pick = self._pick_first_installed(("qwen3.5:9b", self.primary_model))
            if pick:
                choice = ModelChoice(pick, role, "empirically verified 4/4 coding model (qwen3.5:9b)")
                self.last_choice = choice
                return choice

        if role == "fast" and not tools_attached:
            pick = self._pick_first_installed(("qwen3.5:2b", self.primary_model))
            if pick:
                choice = ModelChoice(pick, role, "lightweight fast conversational reply")
                self.last_choice = choice
                return choice

        if role in {"planning", "recovery"} and len(goal.split()) >= 22:
            pick = self._pick_first_installed(("qwen3.5:9b", self.primary_model))
            if pick:
                choice = ModelChoice(pick, role, "complex multi-step reasoning/recovery")
                self.last_choice = choice
                return choice

        if role == "vision":
            pick = self._pick_first_installed(("qwen3.5:4b", "qwen3.5:9b", self.primary_model))
            if pick:
                choice = ModelChoice(pick, role, "vision-capable Qwen 3.5 model")
                self.last_choice = choice
                return choice

        choice = ModelChoice(self.primary_model, role, "balanced resident tool-calling model")
        self.last_choice = choice
        return choice
