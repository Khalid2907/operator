import os
import stat
from pathlib import Path
from typing import Any

DEFAULT_VAULT_DIR = Path.home() / ".rivo-private"


def _chmod_safe(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


class PrivateVault:
    """Isolated, owner-only (chmod 700/600) storage vault OUTSIDE the Git repository.

    Because this directory lives at `~/.rivo-private/` (outside the code repo),
    personal memory, training datasets, voice recordings, and user policies can
    NEVER be accidentally staged or pushed to a public GitHub repository.
    """

    def __init__(self, root: Path | str | None = None) -> None:
        env_root = os.getenv("RIVO_PRIVATE_DIR", "").strip()
        if root is not None:
            self.root = Path(root).expanduser().resolve()
        elif env_root:
            self.root = Path(env_root).expanduser().resolve()
        else:
            self.root = DEFAULT_VAULT_DIR.expanduser().resolve()

    @property
    def personal_memory_dir(self) -> Path:
        return self.root / "personal_memory"

    @property
    def training_data_dir(self) -> Path:
        return self.root / "training_data"

    @property
    def db_path(self) -> Path:
        return self.root / "rivo.db"

    @property
    def policy_path(self) -> Path:
        return self.root / "autonomy_policy.json"

    @property
    def blocklist_path(self) -> Path:
        return self.root / "privacy_blocklist.txt"

    @property
    def skills_dir(self) -> Path:
        return self.root / "skills"

    @property
    def signing_pass_path(self) -> Path:
        return self.root / "signing-keychain.pass"

    @property
    def voice_settings_path(self) -> Path:
        return self.root / "voice_settings.json"

    @property
    def personal_voice_db_path(self) -> Path:
        return self.root / "personal_voice.db"

    @property
    def personal_voice_profile_path(self) -> Path:
        return self.root / "personal_voice_profile.json"

    @property
    def chatgpt_export_dir(self) -> Path:
        return self.training_data_dir / "chatgpt_export"

    @property
    def sft_dir(self) -> Path:
        return self.training_data_dir / "sft"

    @property
    def modelfile_path(self) -> Path:
        return self.training_data_dir / "Modelfile.rivo-personal"

    def ensure_initialized(self) -> dict[str, Any]:
        """Create isolated vault directory tree and enforce owner-only permissions (700/600)."""
        subdirs = (
            self.root,
            self.personal_memory_dir,
            self.skills_dir,
            self.training_data_dir,
            self.training_data_dir / "conversations",
            self.training_data_dir / "writing_samples",
            self.training_data_dir / "voice_recordings",
            self.training_data_dir / "eval_sets",
        )
        for d in subdirs:
            d.mkdir(parents=True, exist_ok=True)
            _chmod_safe(d, 0o700)

        readme = self.training_data_dir / "README.local.txt"
        if not readme.exists():
            readme.write_text(
                "RIVO PRIVATE TRAINING VAULT (LOCAL ONLY — NEVER PUSH TO PUBLIC GIT)\n"
                "===================================================================\n"
                "Place personal training datasets inside these isolated folders:\n"
                "  - conversations/    : curated personal chat/instruction examples\n"
                "  - writing_samples/  : personal writing style samples\n"
                "  - voice_recordings/ : personal audio recordings (owned by you)\n"
                "  - eval_sets/        : private personal evaluation benchmarks\n\n"
                "Permissions: directory 700 (owner only), files 600 (owner read/write only).\n"
                "This entire ~/.rivo-private folder lives OUTSIDE the public Git repo.\n",
                encoding="utf-8",
            )
            _chmod_safe(readme, 0o600)

        if not self.blocklist_path.exists():
            self.blocklist_path.write_text(
                "# Local-only privacy blocklist (one case-insensitive substring per line).\n"
                "# Used by scripts/privacy_guard.py in pre-commit and pre-push git hooks.\n"
                "# Lines starting with # are ignored. This file NEVER enters Git.\n",
                encoding="utf-8",
            )
            _chmod_safe(self.blocklist_path, 0o600)

        self.harden_permissions()
        return self.status()

    def harden_permissions(self) -> int:
        """Recursively enforce 0700 on vault dirs and 0600 on vault files."""
        fixed = 0
        if not self.root.exists():
            return 0
        _chmod_safe(self.root, 0o700)
        for dirpath, dirnames, filenames in os.walk(self.root):
            dpath = Path(dirpath)
            _chmod_safe(dpath, 0o700)
            for dn in dirnames:
                _chmod_safe(dpath / dn, 0o700)
                fixed += 1
            for fn in filenames:
                _chmod_safe(dpath / fn, 0o600)
                fixed += 1
        return fixed

    def is_inside_repo(self, repo_root: Path) -> bool:
        return self.root.is_relative_to(repo_root.resolve())

    def status(self) -> dict[str, Any]:
        mode_str = ""
        if self.root.exists():
            mode_str = stat.filemode(self.root.stat().st_mode)
        return {
            "vault_root": str(self.root),
            "exists": self.root.exists(),
            "permissions": mode_str,
            "personal_memory_dir": str(self.personal_memory_dir),
            "training_data_dir": str(self.training_data_dir),
            "db_path": str(self.db_path),
            "blocklist_configured": self.blocklist_path.exists(),
        }
