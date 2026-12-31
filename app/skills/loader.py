import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.tools.registry import ToolRegistry, ToolSpec

_SAFE_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_FRONTMATTER_RE = re.compile(r"^---\s*\n([\s\S]*?)\n---\s*\n([\s\S]*)$")


@dataclass(frozen=True)
class SkillEntry:
    name: str
    description: str
    path: Path
    source: str  # "bundled" or "private"


class ReadSkillArgs(BaseModel):
    name: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Skill name from the Skills Catalog (e.g. 'macos-desktop-control').",
    )


def _parse_frontmatter(raw: str, fallback_name: str) -> tuple[str, str, str]:
    """Parse lightweight YAML-like frontmatter without external dependencies."""
    text = raw.lstrip("\ufeff")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        first_line = next((ln.strip("# ").strip() for ln in text.splitlines() if ln.strip()), "")
        return fallback_name, first_line[:160], text.strip()

    header, body = match.group(1), match.group(2).strip()
    meta: dict[str, str] = {}
    for line in header.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key:
            meta[key] = val

    name = meta.get("name", fallback_name).strip().lower()
    desc = meta.get("description", "").strip()
    if not desc:
        desc = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), name)
    return name, desc[:180], body


class SkillRegistry:
    """Progressive-disclosure SKILL.md playbook loader (adapted from OpenClaw).

    Injects only a compact 1-line catalog (< 650 chars) into the system prompt; the model
    loads full step-by-step instructions on demand via `read_skill(name)` to save tokens
    on local 4B/9B models. Supports private user overrides in `~/.rivo-private/skills/`.
    """

    def __init__(self, search_dirs: list[tuple[Path, str]] | None = None) -> None:
        if search_dirs is None:
            repo_root = Path(__file__).resolve().parents[2]
            search_dirs = [(repo_root / "skills", "bundled")]
        self._search_dirs = search_dirs
        self._skills: dict[str, SkillEntry] = {}
        self.refresh()

    def refresh(self) -> int:
        found: dict[str, SkillEntry] = {}
        for base_dir, source in self._search_dirs:
            if not base_dir.exists() or not base_dir.is_dir():
                continue
            for skill_md in sorted(base_dir.glob("*/SKILL.md")):
                if not skill_md.is_file():
                    continue
                folder_name = skill_md.parent.name.strip().lower()
                try:
                    raw = skill_md.read_text(encoding="utf-8")
                except OSError:
                    continue
                name, desc, _ = _parse_frontmatter(raw, folder_name)
                if not _SAFE_SKILL_NAME_RE.match(name):
                    continue
                # Later search dirs (e.g. ~/.rivo-private/skills) override bundled skills
                found[name] = SkillEntry(
                    name=name,
                    description=desc,
                    path=skill_md.resolve(),
                    source=source,
                )
        self._skills = found
        return len(found)

    def list_skills(self) -> list[SkillEntry]:
        return [self._skills[k] for k in sorted(self._skills.keys())]

    def get(self, name: str) -> SkillEntry | None:
        return self._skills.get(name.strip().lower())

    def format_catalog(self, *, max_chars: int = 650) -> str:
        """Render a tiny 1-line-per-skill index suitable for a 4B local model system prompt."""
        entries = self.list_skills()
        if not entries:
            return ""
        lines = [
            "AVAILABLE SKILLS (call `read_skill(name)` when a workflow below applies):"
        ]
        used = len(lines[0])
        for entry in entries:
            line = f"- {entry.name}: {entry.description}"
            if used + len(line) + 1 > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    def read_skill(self, name: str, *, max_chars: int = 4500) -> dict[str, Any]:
        clean = name.strip().lower()
        if not _SAFE_SKILL_NAME_RE.match(clean):
            raise ValueError(f"Invalid skill name: '{name}'.")
        entry = self._skills.get(clean)
        if entry is None:
            available = ", ".join(sorted(self._skills.keys())) or "none"
            raise FileNotFoundError(
                f"Skill '{clean}' not found. Available skills: {available}."
            )
        raw = entry.path.read_text(encoding="utf-8")
        _, desc, body = _parse_frontmatter(raw, clean)
        truncated = len(body) > max_chars
        return {
            "name": entry.name,
            "description": desc,
            "source": entry.source,
            "instructions": body[:max_chars],
            "truncated": truncated,
        }


def register_skill_tools(registry: ToolRegistry, skills: SkillRegistry) -> None:
    """Register `read_skill` tool for on-demand progressive skill disclosure."""

    def read_skill(name: str) -> dict[str, Any]:
        return skills.read_skill(name)

    registry.register(
        ToolSpec(
            name="read_skill",
            description="Load step-by-step playbook instructions for a named Rivo skill from the Skills Catalog.",
            args_model=ReadSkillArgs,
            handler=read_skill,
            risk_level="safe",
            permission_category="screen_observation",
        )
    )
