from dataclasses import dataclass
from typing import Any, Literal

ProfileName = Literal[
    "tool_call",
    "voice_control",
    "guide",
    "planning",
    "reasoning",
    "recovery",
    "vision",
    "conversational",
]


@dataclass(frozen=True)
class InferenceProfile:
    """Tuned Ollama inference hyperparameters tailored for local 2B/4B/9B models on 16GB M5."""

    name: ProfileName
    temperature: float
    top_p: float
    repeat_penalty: float
    num_ctx: int
    think: bool = False
    num_predict: int | None = None

    def to_ollama_options(self) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "temperature": self.temperature,
            "top_p": self.top_p,
            "repeat_penalty": self.repeat_penalty,
            "num_ctx": self.num_ctx,
        }
        if self.num_predict is not None:
            opts["num_predict"] = self.num_predict
        return opts


# IMPORTANT (empirically verified on Ollama 0.40.26 + qwen3.5:4b):
# Keep repeat_penalty=1.0 on tool/JSON profiles! Setting repeat_penalty > 1.0 penalizes
# closing XML tags (</function>, </parameter>) in Qwen 3.5's native tool-call format,
# triggering Ollama HTTP 500 ("XML syntax error: element <function> closed by </parameter>").
PROFILES: dict[ProfileName, InferenceProfile] = {
    "tool_call": InferenceProfile(
        name="tool_call",
        temperature=0.1,
        top_p=0.9,
        repeat_penalty=1.0,
        num_ctx=16384,
        think=False,
    ),
    # Low-latency SkyDive-style voice desktop control: tight deterministic tool selection
    # + bounded output budget so spoken replies stay fast and crisp (1-2 sentences).
    "voice_control": InferenceProfile(
        name="voice_control",
        temperature=0.08,
        top_p=0.88,
        repeat_penalty=1.0,
        num_ctx=12288,
        think=False,
        num_predict=512,
    ),
    # SkyDive Guide mode: fast visual annotation + concise coaching without mutating clicks.
    "guide": InferenceProfile(
        name="guide",
        temperature=0.15,
        top_p=0.9,
        repeat_penalty=1.0,
        num_ctx=12288,
        think=False,
        num_predict=384,
    ),
    "planning": InferenceProfile(
        name="planning",
        temperature=0.15,
        top_p=0.9,
        repeat_penalty=1.0,
        num_ctx=16384,
        think=False,
    ),
    "reasoning": InferenceProfile(
        name="reasoning",
        temperature=0.25,
        top_p=0.92,
        repeat_penalty=1.0,
        num_ctx=16384,
        think=False,
    ),
    "recovery": InferenceProfile(
        name="recovery",
        temperature=0.2,
        top_p=0.9,
        repeat_penalty=1.0,
        num_ctx=16384,
        think=False,
    ),
    "vision": InferenceProfile(
        name="vision",
        temperature=0.15,
        top_p=0.9,
        repeat_penalty=1.0,
        num_ctx=16384,
        think=False,
    ),
    "conversational": InferenceProfile(
        name="conversational",
        temperature=0.45,
        top_p=0.92,
        repeat_penalty=1.0,
        num_ctx=16384,
        think=False,
    ),
}


@dataclass(frozen=True)
class InferenceMetrics:
    model: str
    prompt_tokens: int = 0
    eval_tokens: int = 0
    prompt_eval_ms: int = 0
    eval_ms: int = 0
    total_ms: int = 0
    tokens_per_sec: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "prompt_tokens": self.prompt_tokens,
            "eval_tokens": self.eval_tokens,
            "prompt_eval_ms": self.prompt_eval_ms,
            "eval_ms": self.eval_ms,
            "total_ms": self.total_ms,
            "tokens_per_sec": self.tokens_per_sec,
        }


def get_profile(name: ProfileName, *, adaptive_think: bool = False) -> InferenceProfile:
    """Return a tuned InferenceProfile, optionally enabling native thinking on recovery/reasoning."""
    base = PROFILES[name]
    if adaptive_think and name in {"recovery", "reasoning"}:
        return InferenceProfile(
            name=base.name,
            temperature=base.temperature,
            top_p=base.top_p,
            repeat_penalty=base.repeat_penalty,
            num_ctx=base.num_ctx,
            think=True,
            num_predict=base.num_predict,
        )
    return base
