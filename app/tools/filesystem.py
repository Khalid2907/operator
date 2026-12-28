import shutil
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.tools.registry import ToolRegistry, ToolSpec

MAX_READ_BYTES = 50_000


def _resolve_safe_path(user_path: str, allowed_root: Path) -> Path:
    """Resolve a path and guarantee it stays inside allowed_root."""
    root = allowed_root.resolve()
    target = (root / user_path).resolve()
    if not target.is_relative_to(root):
        raise PermissionError(
            f"Blocked path '{user_path}': escapes allowed workspace '{root}'."
        )
    return target


class ListDirectoryArgs(BaseModel):
    path: str = Field(
        default=".",
        description="Relative directory path inside the workspace (default: '.')",
    )


class ReadFileArgs(BaseModel):
    path: str = Field(..., min_length=1, description="Relative path to a UTF-8 text file")


class SearchFilesArgs(BaseModel):
    pattern: str = Field(
        ...,
        min_length=1,
        description="Glob pattern to match files, e.g. '*.pdf' or '*.txt'",
    )


class CreateDirectoryArgs(BaseModel):
    path: str = Field(
        ...,
        min_length=1,
        description="Relative path for the new directory inside the workspace",
    )


class CreateFileArgs(BaseModel):
    path: str = Field(..., min_length=1, description="Relative path for the new text file")
    content: str = Field(default="", description="Text content to write into the file")


class MoveFileArgs(BaseModel):
    source: str = Field(..., min_length=1, description="Current relative path of the file")
    destination: str = Field(
        ...,
        min_length=1,
        description="Target relative path inside the workspace",
    )


def register_filesystem_tools(registry: ToolRegistry, allowed_root: Path) -> None:
    """Register sandboxed filesystem tools locked to allowed_root."""
    root = allowed_root.resolve()
    root.mkdir(parents=True, exist_ok=True)

    def list_directory(path: str = ".") -> list[dict[str, Any]]:
        target = _resolve_safe_path(path, root)
        if not target.exists():
            raise FileNotFoundError(f"Directory not found: '{path}'.")
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{path}'.")

        entries: list[dict[str, Any]] = []
        for item in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            rel = str(item.relative_to(root))
            entries.append(
                {
                    "path": rel,
                    "type": "directory" if item.is_dir() else "file",
                    "size_bytes": item.stat().st_size if item.is_file() else None,
                }
            )
        return entries

    def read_file(path: str) -> str:
        target = _resolve_safe_path(path, root)
        if not target.exists():
            raise FileNotFoundError(f"File not found: '{path}'.")
        if not target.is_file():
            raise IsADirectoryError(f"Path is a directory, not a file: '{path}'.")

        size = target.stat().st_size
        if size > MAX_READ_BYTES:
            raw = target.read_bytes()[:MAX_READ_BYTES]
            text = raw.decode("utf-8", errors="replace")
            return f"{text}\n\n[Truncated: showing first {MAX_READ_BYTES} of {size} bytes]"

        return target.read_text(encoding="utf-8", errors="replace")

    def search_files(pattern: str) -> list[str]:
        matches: list[str] = []
        for item in sorted(root.rglob(pattern)):
            if item.resolve().is_relative_to(root):
                matches.append(str(item.relative_to(root)))
        return matches

    def create_directory(path: str) -> str:
        target = _resolve_safe_path(path, root)
        if target.exists() and not target.is_dir():
            raise FileExistsError(
                f"A file already exists at '{path}'; cannot create directory."
            )
        target.mkdir(parents=True, exist_ok=True)
        return f"Created directory '{target.relative_to(root)}'."

    def create_file(path: str, content: str = "") -> str:
        target = _resolve_safe_path(path, root)
        if target.exists():
            raise FileExistsError(
                f"Refusing to overwrite existing file '{path}'."
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Created '{target.relative_to(root)}' ({len(content)} chars)."

    def move_file(source: str, destination: str) -> str:
        src = _resolve_safe_path(source, root)
        dst = _resolve_safe_path(destination, root)
        if not src.exists():
            raise FileNotFoundError(f"Source not found: '{source}'.")
        if dst.exists():
            raise FileExistsError(f"Destination already exists: '{destination}'.")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return f"Moved '{src.relative_to(root)}' -> '{dst.relative_to(root)}'."

    registry.register(
        ToolSpec(
            name="list_directory",
            description="List files and folders inside a workspace directory.",
            args_model=ListDirectoryArgs,
            handler=list_directory,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="read_file",
            description="Read a UTF-8 text file inside the workspace (capped at 50 KB).",
            args_model=ReadFileArgs,
            handler=read_file,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="search_files",
            description="Find files inside the workspace matching a glob pattern (e.g. '*.pdf').",
            args_model=SearchFilesArgs,
            handler=search_files,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="create_directory",
            description="Create a new folder (directory) inside the workspace.",
            args_model=CreateDirectoryArgs,
            handler=create_directory,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="create_file",
            description="Create a new text file inside the workspace (does not overwrite).",
            args_model=CreateFileArgs,
            handler=create_file,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="move_file",
            description="Move or rename a file within the workspace.",
            args_model=MoveFileArgs,
            handler=move_file,
            risk_level="approval_required",
        )
    )
