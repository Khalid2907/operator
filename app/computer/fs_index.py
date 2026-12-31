import mimetypes
import os
import sqlite3
import stat
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Directories skipped unconditionally during indexing (secrets, credentials, caches, VCS)
EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".ssh",
        ".gnupg",
        ".aws",
        ".kube",
        ".azure",
        ".gcloud",
        ".docker",
        ".npm",
        ".pypirc",
        ".password-store",
        ".rivo-private",
        "personal_memory",
        "personal_data",
        "training_data",
        "keychains",
        "cookies",
        "local storage",
        "indexeddb",
        "application support",
        "library",
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".trash",
        "trash",
    }
)

# Sensitive file extensions never indexed for content (and excluded from discovery by default)
EXCLUDED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".jks",
        ".kdbx",
        ".keychain",
        ".keychain-db",
        ".ovpn",
        ".netrc",
        ".sqlite-wal",
        ".sqlite-shm",
    }
)

# Sensitive filename patterns (case-insensitive substring match)
EXCLUDED_NAME_FRAGMENTS: tuple[str, ...] = (
    ".env",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "credentials",
    "secret",
    "token",
    "password",
    "passwd",
    "cookies",
    "login data",
    "local state",
    "web data",
    "keychain",
    "bank_statement",
    "tax_return",
    "credit_card",
)

TEXT_CONTENT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".html",
        ".css",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".csv",
        ".sql",
        ".swift",
        ".sh",
        ".xml",
        ".rst",
    }
)

MAX_CONTENT_PREVIEW_BYTES = 16_384


def is_sensitive_path(path: Path) -> bool:
    """Return True if path matches any sensitive directory, extension, or filename rule."""
    parts_lower = [p.lower() for p in path.parts]
    for part in parts_lower[:-1]:
        if part in EXCLUDED_DIR_NAMES:
            return True
    name_lower = path.name.lower()
    if name_lower in EXCLUDED_DIR_NAMES:
        return True
    if path.suffix.lower() in EXCLUDED_EXTENSIONS:
        return True
    return any(frag in name_lower for frag in EXCLUDED_NAME_FRAGMENTS)


def _file_type_label(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in {".py", ".js", ".ts", ".tsx", ".jsx", ".swift", ".c", ".cpp", ".go", ".rs", ".java", ".sh"}:
        return "code"
    if ext in {".md", ".txt", ".pdf", ".doc", ".docx", ".rtf", ".pages", ".rst"}:
        return "document"
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".heic", ".psd", ".ai", ".fig"}:
        return "image"
    if ext in {".mp4", ".mov", ".mkv", ".webm", ".avi"}:
        return "video"
    if ext in {".mp3", ".wav", ".m4a", ".aac", ".flac"}:
        return "audio"
    if ext in {".json", ".yaml", ".yml", ".toml", ".csv", ".xlsx", ".xml", ".sql"}:
        return "data"
    if ext in {".zip", ".tar", ".gz", ".7z", ".rar", ".dmg"}:
        return "archive"
    mime, _ = mimetypes.guess_type(str(path))
    if mime:
        return mime.split("/", 1)[0]
    return "other"


class FilesystemIndex:
    """Safe, local SQLite filesystem metadata & snippet index for authorized directories.

    Enforces explicit exclusions for credentials, SSH keys, browser cookies, keychains,
    and private financial files. Only scans roots explicitly authorized by the caller.
    """

    def __init__(self, db_path: Path | str = "data/rivo.db", *, authorized_roots: list[Path] | None = None) -> None:
        self.db_path = Path(db_path)
        self.authorized_roots: list[Path] = [p.resolve() for p in (authorized_roots or [])]
        self._lock = threading.RLock()
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            if str(self.db_path) != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fs_index (
                    path TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    extension TEXT NOT NULL,
                    file_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    modified_at TEXT NOT NULL,
                    parent_dir TEXT NOT NULL,
                    permissions TEXT NOT NULL,
                    content_preview TEXT NOT NULL DEFAULT '',
                    indexed_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_fs_filename ON fs_index(filename)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_fs_ext ON fs_index(extension)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_fs_parent ON fs_index(parent_dir)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_fs_mod ON fs_index(modified_at)")
            self._conn.commit()

    def _ensure_authorized(self, target: Path) -> Path:
        resolved = target.resolve()
        if not self.authorized_roots:
            return resolved
        if not any(resolved.is_relative_to(root) for root in self.authorized_roots):
            allowed = ", ".join(str(r) for r in self.authorized_roots)
            raise PermissionError(
                f"Directory '{resolved}' is outside authorized indexing roots ({allowed})."
            )
        return resolved

    def index_directory(
        self,
        directory: Path | str,
        *,
        max_files: int = 2000,
        index_content: bool = True,
    ) -> dict[str, Any]:
        """Scan an authorized directory, skipping sensitive paths and recording metadata."""
        root = self._ensure_authorized(Path(directory))
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"Directory not found: '{root}'.")

        indexed = 0
        skipped_sensitive = 0
        skipped_errors = 0
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._lock:
            for dirpath, dirnames, filenames in os.walk(root):
                current_dir = Path(dirpath)
                # Prune excluded / symlink directories in-place before descending
                kept_dirs: list[str] = []
                for dname in dirnames:
                    candidate = current_dir / dname
                    if candidate.is_symlink() or is_sensitive_path(candidate):
                        skipped_sensitive += 1
                        continue
                    kept_dirs.append(dname)
                dirnames[:] = kept_dirs

                for fname in filenames:
                    if indexed >= max_files:
                        break
                    fpath = current_dir / fname
                    if fpath.is_symlink() or is_sensitive_path(fpath):
                        skipped_sensitive += 1
                        continue
                    try:
                        st = fpath.stat()
                    except OSError:
                        skipped_errors += 1
                        continue

                    ext = fpath.suffix.lower()
                    preview = ""
                    if index_content and ext in TEXT_CONTENT_EXTENSIONS and st.st_size <= 512_000:
                        try:
                            raw = fpath.read_bytes()[:MAX_CONTENT_PREVIEW_BYTES]
                            preview = raw.decode("utf-8", errors="ignore")
                        except OSError:
                            preview = ""

                    mod_iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
                    perms = stat.filemode(st.st_mode)
                    self._conn.execute(
                        """
                        INSERT INTO fs_index (
                            path, filename, extension, file_type, size_bytes,
                            modified_at, parent_dir, permissions, content_preview, indexed_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(path) DO UPDATE SET
                            filename = excluded.filename,
                            extension = excluded.extension,
                            file_type = excluded.file_type,
                            size_bytes = excluded.size_bytes,
                            modified_at = excluded.modified_at,
                            parent_dir = excluded.parent_dir,
                            permissions = excluded.permissions,
                            content_preview = excluded.content_preview,
                            indexed_at = excluded.indexed_at
                        """,
                        (
                            str(fpath),
                            fpath.name,
                            ext,
                            _file_type_label(fpath),
                            int(st.st_size),
                            mod_iso,
                            str(fpath.parent),
                            perms,
                            preview,
                            now_iso,
                        ),
                    )
                    indexed += 1
                if indexed >= max_files:
                    break
            self._conn.commit()

        return {
            "directory": str(root),
            "files_indexed": indexed,
            "skipped_sensitive": skipped_sensitive,
            "skipped_errors": skipped_errors,
            "truncated": indexed >= max_files,
        }

    def search(
        self,
        *,
        filename: str = "",
        extension: str = "",
        directory: str = "",
        content_query: str = "",
        keywords: str = "",
        modified_since: str = "",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Search indexed files by filename, extension, directory, content, keywords, or date."""
        clauses: list[str] = []
        params: list[Any] = []

        if filename.strip():
            clauses.append("LOWER(filename) LIKE ?")
            params.append(f"%{filename.strip().lower()}%")
        if extension.strip():
            ext = extension.strip().lower()
            if not ext.startswith("."):
                ext = f".{ext}"
            clauses.append("extension = ?")
            params.append(ext)
        if directory.strip():
            clauses.append("LOWER(parent_dir) LIKE ?")
            params.append(f"%{directory.strip().lower()}%")
        if content_query.strip():
            clauses.append("LOWER(content_preview) LIKE ?")
            params.append(f"%{content_query.strip().lower()}%")
        if keywords.strip():
            for kw in keywords.strip().lower().split():
                clauses.append("(LOWER(filename) LIKE ? OR LOWER(content_preview) LIKE ? OR LOWER(parent_dir) LIKE ?)")
                pat = f"%{kw}%"
                params.extend([pat, pat, pat])
        if modified_since.strip():
            clauses.append("modified_at >= ?")
            params.append(modified_since.strip())

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 200)))
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT path, filename, extension, file_type, size_bytes, modified_at, parent_dir, permissions
                FROM fs_index
                {where}
                ORDER BY modified_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM fs_index").fetchone()[0]
            by_type = self._conn.execute(
                "SELECT file_type, COUNT(*) AS cnt FROM fs_index GROUP BY file_type ORDER BY cnt DESC"
            ).fetchall()
        return {
            "total_files": int(total),
            "by_type": {str(r["file_type"]): int(r["cnt"]) for r in by_type},
            "authorized_roots": [str(r) for r in self.authorized_roots],
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()
