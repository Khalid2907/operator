import shutil
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.fs.organizer import DirectoryOrganizer
from app.fs.scope import FileScope
from app.fs.transactions import TransactionStore
from app.tools.registry import ToolRegistry, ToolSpec

MAX_READ_BYTES = 50_000


def _resolve_safe_path(user_path: str, allowed_root: Path) -> Path:
    """Resolve a path and guarantee it stays inside allowed_root (legacy helper)."""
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
        description="Directory path: workspace-relative, '~/Downloads', '~/Desktop', '~/Documents', or alias like 'Downloads'.",
    )


class InspectDirectoryArgs(BaseModel):
    path: str = Field(
        default=".",
        description="Directory path to inspect with file metadata, categories, hidden/partial flags (e.g. 'Downloads', '.', '~/Desktop').",
    )
    max_entries: int = Field(default=120, ge=1, le=500)


class ReadFileArgs(BaseModel):
    path: str = Field(..., min_length=1, description="Path to a UTF-8 text file in workspace or authorized folders.")


class SearchFilesArgs(BaseModel):
    pattern: str = Field(
        ...,
        min_length=1,
        description="Glob pattern or substring to match filenames, e.g. '*.pdf', '*budget*', or 'notes.txt'.",
    )
    directory: str = Field(
        default=".",
        description="Directory to search inside (default: workspace '.'; also supports 'Downloads', '~/Desktop', etc.).",
    )


class FindDuplicatesArgs(BaseModel):
    path: str = Field(
        default=".",
        description="Directory to scan for exact SHA-256 duplicate files and similar-name copies (read-only).",
    )
    recursive: bool = Field(default=False, description="Also scan nested subdirectories.")


class CreateDirectoryArgs(BaseModel):
    path: str = Field(
        ...,
        min_length=1,
        description="Relative folder path inside workspace (e.g. 'reports'). Only prefix '~/Downloads', '~/Desktop', or '~/Documents' if the user explicitly asks for those folders.",
    )


class CreateFileArgs(BaseModel):
    path: str = Field(
        ...,
        min_length=1,
        description="Relative file path inside workspace (e.g. 'archive/readme.txt'); never overwrites existing files.",
    )
    content: str = Field(default="", description="Text content to write into the file")


class MoveFileArgs(BaseModel):
    source: str = Field(..., min_length=1, description="Current path of the file or folder.")
    destination: str = Field(
        ...,
        min_length=1,
        description="Target path (can include a new filename to move + rename in one step).",
    )


class RenameFileArgs(BaseModel):
    path: str = Field(..., min_length=1, description="Current path of the file or folder to rename.")
    new_name: str = Field(..., min_length=1, description="New filename (same parent folder, no path separators).")


class PlanOrganizationArgs(BaseModel):
    path: str = Field(
        default="Downloads",
        description="Directory to analyze and build a dry-run organization plan for (e.g. 'Downloads', 'downloads_fixture', '~/Desktop').",
    )


class ExecuteOrganizationArgs(BaseModel):
    plan_id: str = Field(
        ...,
        min_length=1,
        description="The plan_id returned by plan_directory_organization.",
    )


class RollbackOrganizationArgs(BaseModel):
    plan_id: str = Field(
        ...,
        min_length=1,
        description="The plan_id / tx_id of a completed or partial organization run to reverse.",
    )


def register_filesystem_tools(
    registry: ToolRegistry,
    allowed_root: Path,
    *,
    scope: FileScope | None = None,
    tx_store: TransactionStore | None = None,
) -> DirectoryOrganizer:
    """Register scope-enforced, post-verified filesystem and directory-organization tools."""
    root = allowed_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    active_scope = scope or FileScope(workspace=root)
    store = tx_store or TransactionStore(Path(tempfile.gettempdir()) / "rivo_fs_tx")
    organizer = DirectoryOrganizer(active_scope, store)

    def _resolve(user_path: str, *, must_exist: bool = False) -> Path:
        return active_scope.resolve(user_path, must_exist=must_exist)

    def list_directory(path: str = ".") -> list[dict[str, Any]]:
        target = _resolve(path, must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{path}'.")

        entries: list[dict[str, Any]] = []
        for item in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if item.name.startswith("."):
                continue
            entries.append(
                {
                    "path": active_scope.display(item),
                    "name": item.name,
                    "type": "directory" if item.is_dir() else "file",
                    "size_bytes": item.stat().st_size if item.is_file() else None,
                }
            )
        return entries

    def inspect_directory(path: str = ".", max_entries: int = 120) -> dict[str, Any]:
        return organizer.inspect_directory(path, max_entries=max_entries)

    def read_file(path: str) -> str:
        target = _resolve(path, must_exist=True)
        if not target.is_file():
            raise IsADirectoryError(f"Path is a directory, not a file: '{path}'.")

        size = target.stat().st_size
        if size > MAX_READ_BYTES:
            raw = target.read_bytes()[:MAX_READ_BYTES]
            text = raw.decode("utf-8", errors="replace")
            return f"{text}\n\n[Truncated: showing first {MAX_READ_BYTES} of {size} bytes]"

        return target.read_text(encoding="utf-8", errors="replace")

    def search_files(pattern: str, directory: str = ".") -> list[str]:
        base = _resolve(directory, must_exist=True)
        if not base.is_dir():
            raise NotADirectoryError(f"Not a directory: '{directory}'.")
        glob_pat = pattern if any(ch in pattern for ch in "*?[]") else f"*{pattern}*"
        matches: list[str] = []
        for item in sorted(base.rglob(glob_pat)):
            if active_scope.is_sensitive(item):
                continue
            if any(part.startswith(".") for part in item.relative_to(base).parts):
                continue
            matches.append(active_scope.display(item))
            if len(matches) >= 100:
                break
        return matches

    def find_duplicate_files(path: str = ".", recursive: bool = False) -> dict[str, Any]:
        return organizer.find_duplicates(path, recursive=recursive)

    def create_directory(path: str) -> dict[str, Any]:
        target = _resolve(path)
        if target.exists() and not target.is_dir():
            raise FileExistsError(
                f"A file already exists at '{path}'; cannot create directory."
            )
        target.mkdir(parents=True, exist_ok=True)
        return {
            "created": active_scope.display(target),
            "absolute_path": str(target),
        }

    def create_file(path: str, content: str = "") -> dict[str, Any]:
        target = _resolve(path)
        if target.exists():
            raise FileExistsError(
                f"Refusing to overwrite existing file '{path}'."
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {
            "created": active_scope.display(target),
            "absolute_path": str(target),
            "chars": len(content),
            "size_bytes": target.stat().st_size,
        }

    def move_file(source: str, destination: str) -> dict[str, Any]:
        src = _resolve(source, must_exist=True)
        dst = _resolve(destination)
        # If destination is an existing directory, place source inside it preserving filename
        if dst.exists() and dst.is_dir():
            dst = dst / src.name
            active_scope.resolve(str(dst))
        if dst.exists():
            raise FileExistsError(f"Destination already exists: '{active_scope.display(dst)}'.")
        dst.parent.mkdir(parents=True, exist_ok=True)
        expected_size = src.stat().st_size if src.is_file() else None
        shutil.move(str(src), str(dst))
        return {
            "source": active_scope.display(src),
            "destination": active_scope.display(dst),
            "source_abs": str(src),
            "destination_abs": str(dst),
            "expected_size": expected_size,
        }

    def rename_file(path: str, new_name: str) -> dict[str, Any]:
        clean_name = new_name.strip()
        if not clean_name or "/" in clean_name or "\\" in clean_name or clean_name in {".", ".."}:
            raise ValueError(f"Invalid filename for rename: '{new_name}'.")
        src = _resolve(path, must_exist=True)
        dst = active_scope.resolve(str(src.parent / clean_name))
        if dst.exists():
            raise FileExistsError(f"Target name already exists: '{clean_name}'.")
        expected_size = src.stat().st_size if src.is_file() else None
        shutil.move(str(src), str(dst))
        return {
            "source": active_scope.display(src),
            "destination": active_scope.display(dst),
            "source_abs": str(src),
            "destination_abs": str(dst),
            "expected_size": expected_size,
        }

    def plan_directory_organization(path: str = "Downloads") -> dict[str, Any]:
        return organizer.plan_organization(path)

    def execute_directory_organization(plan_id: str) -> dict[str, Any]:
        return organizer.execute_plan(plan_id)

    def rollback_organization(plan_id: str) -> dict[str, Any]:
        return store.rollback(plan_id)

    # Deterministic post-action verifiers (never claim success without disk evidence)
    def _verify_dir_created(_args: dict[str, Any], result: Any) -> dict[str, Any]:
        p = Path(result["absolute_path"])
        ok = p.is_dir()
        return {"verified": ok, "evidence": f"{result['created']} is_dir={ok}"}

    def _verify_file_created(_args: dict[str, Any], result: Any) -> dict[str, Any]:
        p = Path(result["absolute_path"])
        ok = p.is_file() and p.stat().st_size == result["size_bytes"]
        return {"verified": ok, "evidence": f"{result['created']} is_file={p.is_file()} bytes={result['size_bytes']}"}

    def _verify_moved(_args: dict[str, Any], result: Any) -> dict[str, Any]:
        src = Path(result["source_abs"])
        dst = Path(result["destination_abs"])
        size_ok = True
        if result.get("expected_size") is not None and dst.is_file():
            size_ok = dst.stat().st_size == result["expected_size"]
        ok = dst.exists() and (not src.exists()) and size_ok
        return {
            "verified": ok,
            "evidence": f"{result['source']} -> {result['destination']} exists={dst.exists()} src_gone={not src.exists()}",
        }

    def _verify_org_exec(_args: dict[str, Any], result: Any) -> dict[str, Any]:
        ok = bool(result.get("verified"))
        return {
            "verified": ok,
            "evidence": (
                f"status={result.get('status')} verified={result.get('verified_count')}/{result.get('total_planned')} "
                f"failed={result.get('failed_count')}"
            ),
        }

    registry.register(
        ToolSpec(
            name="list_directory",
            description="List files and folders inside workspace, Downloads, Desktop, or Documents.",
            args_model=ListDirectoryArgs,
            handler=list_directory,
            risk_level="safe",
            permission_category="filesystem_read",
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="inspect_directory",
            description="Inspect a folder with full metadata: file types, categories, hidden/partial downloads, and existing subfolders.",
            args_model=InspectDirectoryArgs,
            handler=inspect_directory,
            risk_level="safe",
            permission_category="filesystem_read",
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="read_file",
            description="Read a UTF-8 text file inside workspace or authorized user folders (capped at 50 KB).",
            args_model=ReadFileArgs,
            handler=read_file,
            risk_level="safe",
            permission_category="filesystem_read",
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="search_files",
            description="Search for files by filename or glob pattern (e.g. '*.pdf', 'budget') in workspace or Downloads/Desktop/Documents.",
            args_model=SearchFilesArgs,
            handler=search_files,
            risk_level="safe",
            permission_category="filesystem_read",
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="find_duplicate_files",
            description="Detect exact byte-identical duplicate files (SHA-256) and similar-name copies without modifying anything.",
            args_model=FindDuplicatesArgs,
            handler=find_duplicate_files,
            risk_level="safe",
            permission_category="filesystem_read",
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="create_directory",
            description="Create a new folder inside workspace or authorized folders (verified on disk).",
            args_model=CreateDirectoryArgs,
            handler=create_directory,
            risk_level="safe",
            permission_category="filesystem_write",
            verifier=_verify_dir_created,
        )
    )
    registry.register(
        ToolSpec(
            name="create_file",
            description="Create a new text file (never overwrites existing files; verified on disk).",
            args_model=CreateFileArgs,
            handler=create_file,
            risk_level="safe",
            permission_category="filesystem_write",
            verifier=_verify_file_created,
        )
    )
    registry.register(
        ToolSpec(
            name="move_file",
            description="Move or move+rename a file or folder safely (never overwrites; verified on disk).",
            args_model=MoveFileArgs,
            handler=move_file,
            risk_level="approval_required",
            permission_category="filesystem_write",
            verifier=_verify_moved,
        )
    )
    registry.register(
        ToolSpec(
            name="rename_file",
            description="Rename a file or folder in place (never overwrites; verified on disk).",
            args_model=RenameFileArgs,
            handler=rename_file,
            risk_level="approval_required",
            permission_category="filesystem_write",
            verifier=_verify_moved,
        )
    )
    registry.register(
        ToolSpec(
            name="plan_directory_organization",
            description=(
                "Dry-run organizer for Downloads/Desktop/Documents/workspace: inspects files, adapts to existing folders, "
                "detects duplicates & conflicts, skips hidden/partial downloads, and returns a plan_id without moving files."
            ),
            args_model=PlanOrganizationArgs,
            handler=plan_directory_organization,
            risk_level="safe",
            permission_category="filesystem_read",
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="execute_directory_organization",
            description=(
                "Execute a dry-run organization plan_id in one authorized transaction with per-file post-move "
                "SHA-256 verification and full rollback support. Always call plan_directory_organization first."
            ),
            args_model=ExecuteOrganizationArgs,
            handler=execute_directory_organization,
            risk_level="approval_required",
            permission_category="downloads",
            verifier=_verify_org_exec,
            timeout_seconds=120.0,
        )
    )
    registry.register(
        ToolSpec(
            name="rollback_organization",
            description="Reverse a previously executed directory organization transaction by plan_id and remove empty folders it created.",
            args_model=RollbackOrganizationArgs,
            handler=rollback_organization,
            risk_level="approval_required",
            permission_category="filesystem_write",
            timeout_seconds=120.0,
        )
    )

    return organizer
