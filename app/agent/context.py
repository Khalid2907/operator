import json
from collections import deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ConversationTurn:
    user_goal: str
    assistant_reply: str
    tools_summary: str = ""


class ConversationBuffer:
    """Bounded sliding-window multi-turn conversation history for Orchestrator.

    Enables natural follow-up commands ("now read the first one", "click that link")
    while keeping prompt token overhead tightly capped for local 4B models.
    """

    def __init__(self, *, max_turns: int = 6, max_total_chars: int = 6_000) -> None:
        self.max_turns = max(1, max_turns)
        self.max_total_chars = max(1_000, max_total_chars)
        self._turns: deque[ConversationTurn] = deque(maxlen=self.max_turns)

    def add_turn(
        self,
        user_goal: str,
        assistant_reply: str,
        *,
        tools_summary: str = "",
    ) -> None:
        clean_user = user_goal.strip()[:800]
        clean_reply = assistant_reply.strip()[:1200]
        clean_tools = tools_summary.strip()[:500]
        if not clean_user and not clean_reply:
            return
        self._turns.append(
            ConversationTurn(
                user_goal=clean_user,
                assistant_reply=clean_reply,
                tools_summary=clean_tools,
            )
        )

    def to_messages(self) -> list[dict[str, Any]]:
        """Render recent turns as user/assistant messages fitting within max_total_chars."""
        if not self._turns:
            return []

        selected: list[ConversationTurn] = []
        used = 0
        for turn in reversed(self._turns):
            cost = len(turn.user_goal) + len(turn.assistant_reply) + len(turn.tools_summary)
            if selected and (used + cost) > self.max_total_chars:
                break
            selected.append(turn)
            used += cost

        messages: list[dict[str, Any]] = []
        for turn in reversed(selected):
            messages.append({"role": "user", "content": turn.user_goal})
            reply = turn.assistant_reply
            if turn.tools_summary:
                reply = f"[Tools used: {turn.tools_summary}]\n{reply}"
            messages.append({"role": "assistant", "content": reply})
        return messages

    def clear(self) -> None:
        self._turns.clear()

    def __len__(self) -> int:
        return len(self._turns)


def _compact_value(value: Any, *, max_list: int = 25, max_str: int = 2_400, depth: int = 0) -> Any:
    if depth >= 4:
        text = str(value)
        return text if len(text) <= 240 else f"{text[:240]}…[truncated]"
    if isinstance(value, str):
        if len(value) <= max_str:
            return value
        return f"{value[:max_str]}…[truncated {len(value) - max_str} chars]"
    if isinstance(value, list):
        if len(value) <= max_list:
            return [_compact_value(v, max_list=max_list, max_str=max_str, depth=depth + 1) for v in value]
        head = [_compact_value(v, max_list=max_list, max_str=max_str, depth=depth + 1) for v in value[:max_list]]
        head.append(f"... ({len(value) - max_list} more items truncated)")
        return head
    if isinstance(value, dict):
        return {
            str(k): _compact_value(v, max_list=max_list, max_str=max_str, depth=depth + 1)
            for k, v in value.items()
        }
    return value


def compact_tool_outcome(outcome: dict[str, Any], *, max_chars: int = 3_600) -> str:
    """Serialize a tool outcome into compact JSON without blowing up a 4B model's context."""
    raw = json.dumps(outcome, ensure_ascii=False, default=str)
    if len(raw) <= max_chars:
        return raw

    compacted = _compact_value(outcome, max_list=20, max_str=1_800)
    text = json.dumps(compacted, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return text

    # Hard fallback preserving core status/verification/error fields
    minimal = {
        "ok": outcome.get("ok"),
        "verified": outcome.get("verified"),
        "verification": outcome.get("verification"),
        "decision": outcome.get("decision"),
        "error": outcome.get("error"),
        "recovery_hint": outcome.get("recovery_hint"),
        "result_preview": str(outcome.get("result", ""))[: max(400, max_chars - 500)],
        "truncated": True,
    }
    return json.dumps(minimal, ensure_ascii=False, default=str)
