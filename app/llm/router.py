"""RAM-aware local Ollama model router for 16 GB Apple Silicon machines.

Avoids blindly swapping 8-9 GB models on every turn (which stalls Ollama for 5-15s
and triggers memory pressure on 16 GB unified memory), while allowing specialized
models for voice control, Guide annotations, coding, complex planning, lightweight
Q&A, or vision when installed and enabled.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Literal

import requests

RoutingMode = Literal["pinned", "auto"]
TaskRole = Literal[
    "fast",
    "voice_control",
    "guide",
    "tool_call",
    "planning",
    "coding",
    "vision",
    "recovery",
]

_CODING_HINTS = re.compile(
    r"\b(?:python|javascript|typescript|swift|rust|sql|refactor|debug|traceback|stack\s*trace|"
    r"algorithm|function|class|regex|pytest|unittest|code|script|dockerfile|api\s+endpoint)\b",
    re.IGNORECASE,
)
_LIGHTWEIGHT_CHAT_HINTS = re.compile(
    r"^(?:hi|hello|hey|thanks|thank you|ok|okay|what is \d|who are you|good morning|ازيك|اهلا|شكرا)\b",
    re.IGNORECASE,
)
_MULTI_STEP_VOICE_HINTS = re.compile(
    r"\b(?:and\s+then|then|compare|research|report|organize|draft\s+an?\s+email|summarize\s+all)\b",
    re.IGNORECASE,
)

# Models > ~6 GB that add ~2-3s latency on quick single-step voice turns when used unnecessarily.
_HEAVY_MODEL_MARKERS = (":9b", ":14b", ":16b", ":32b", "deepseek-coder")


def _is_heavy_model(model_name: str) -> bool:
    low = (model_name or "").lower()
    return any(marker in low for marker in _HEAVY_MODEL_MARKERS)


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

    def classify_goal_role(
        self,
        goal: str,
        *,
        has_tools: bool = True,
        has_images: bool = False,
        voice_origin: bool = False,
        navigation_mode: str | None = None,
    ) -> TaskRole:
        if has_images:
            return "vision"
        if navigation_mode == "guide":
            return "guide"
        clean = goal.strip()
        if not has_tools and len(clean.split()) <= 10 and _LIGHTWEIGHT_CHAT_HINTS.match(clean):
            return "fast"
        if not has_tools and _CODING_HINTS.search(clean) and len(clean.split()) >= 10:
            return "coding"
        if voice_origin:
            return "voice_control"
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

        # Empirically validated on M5 16 GB unified memory (docs/architecture/RIVO_SKYDIVE_VOICE_RESEARCH.md):
        # - qwen3.5:2b (3.1 GB, MLX): 3/3 voice-control tools, 757-1059ms warm (~44 tok/s)
        # - qwen3.5:4b / rivo-personal:latest (4.0 GB, MLX): 3/3 voice-control & 4/4 general, 965-1754ms (~33 tok/s)
        # - qwen3.5:9b (7.6 GB, MLX): 3/3 voice-control & 4/4 complex/coding, 2581-3355ms (~23 tok/s)
        # - deepseek-coder-v2 (8.9 GB, ggml): NO native Ollama tool calling -> excluded from routing!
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

        if role == "guide":
            # Guide mode wants low-latency annotation (~1.0-1.7s); avoid 7.6 GB 9B swap when 4B/2B is available.
            if _is_heavy_model(self.primary_model):
                pick = self._pick_first_installed(
                    ("rivo-personal:latest", "qwen3.5:4b", "qwen3.5:2b", self.primary_model)
                )
            else:
                pick = self._pick_first_installed((self.primary_model, "qwen3.5:4b", "qwen3.5:2b"))
            if pick:
                choice = ModelChoice(pick, role, "low-latency SkyDive Guide visual annotation model")
                self.last_choice = choice
                return choice

        if role == "voice_control":
            words = len(goal.strip().split())
            is_short_single_step = words <= 12 and not _MULTI_STEP_VOICE_HINTS.search(goal)
            if not tools_attached:
                pick = self._pick_first_installed(("qwen3.5:2b", self.primary_model))
                if pick:
                    choice = ModelChoice(pick, role, "ultra-fast voice Q&A without tools")
                    self.last_choice = choice
                    return choice
            if is_short_single_step and _is_heavy_model(self.primary_model):
                # Avoid 3.3s 9B latency on short voice clicks/redirects by dropping to verified 4B/2B.
                pick = self._pick_first_installed(
                    ("rivo-personal:latest", "qwen3.5:4b", "qwen3.5:2b", self.primary_model)
                )
                if pick:
                    choice = ModelChoice(pick, role, "low-latency voice desktop control (avoiding heavy 9B turn)")
                    self.last_choice = choice
                    return choice
            # Otherwise keep the resident 4B/2B primary model warm to avoid 16 GB RAM swap thrashing!
            choice = ModelChoice(self.primary_model, role, "resident low-latency voice-control model")
            self.last_choice = choice
            return choice

        if role in {"planning", "recovery"} and len(goal.split()) >= 22:
            pick = self._pick_first_installed(("qwen3.5:9b", self.primary_model))
            if pick:
                choice = ModelChoice(pick, role, "complex multi-step reasoning/recovery")
                self.last_choice = choice
                return choice

        if role == "vision":
            pick = self._pick_first_installed(("qwen3.5:4b", "rivo-personal:latest", "qwen3.5:9b", self.primary_model))
            if pick:
                choice = ModelChoice(pick, role, "vision-capable Qwen 3.5 model")
                self.last_choice = choice
                return choice

        choice = ModelChoice(self.primary_model, role, "balanced resident tool-calling model")
        self.last_choice = choice
        return choice
