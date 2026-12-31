import stat
import tempfile
import unittest
from pathlib import Path

from app.computer.fs_index import is_sensitive_path
from app.security.vault import PrivateVault
from scripts.privacy_guard import check_path_violation, load_local_blocklist, scan_text


class TestPrivateVaultAndPrivacyGuard(unittest.TestCase):
    def test_private_vault_initializes_with_owner_only_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "public_repo"
            repo.mkdir()
            vault_dir = root / ".rivo-private"

            vault = PrivateVault(vault_dir)
            st = vault.ensure_initialized()

            self.assertTrue(st["exists"])
            self.assertFalse(vault.is_inside_repo(repo))
            self.assertTrue((vault.training_data_dir / "conversations").is_dir())
            self.assertTrue((vault.training_data_dir / "writing_samples").is_dir())
            self.assertTrue((vault.training_data_dir / "voice_recordings").is_dir())
            self.assertTrue(vault.blocklist_path.is_file())

            # Verify 0700 on directories and 0600 on files
            dir_mode = stat.S_IMODE(vault.root.stat().st_mode)
            file_mode = stat.S_IMODE(vault.blocklist_path.stat().st_mode)
            self.assertEqual(dir_mode, 0o700)
            self.assertEqual(file_mode, 0o600)

    def test_privacy_guard_blocks_paths_secrets_and_local_blocklist(self) -> None:
        self.assertIsNotNone(check_path_violation("data/rivo.db"))
        self.assertIsNotNone(check_path_violation("training_data/sample.jsonl"))
        self.assertIsNotNone(check_path_violation("personal_memory/profile/identity.json"))
        self.assertIsNotNone(check_path_violation("voice/recording.wav"))
        self.assertIsNotNone(check_path_violation(".env"))
        self.assertIsNone(check_path_violation("app/security/vault.py"))

        with tempfile.TemporaryDirectory() as tmp:
            bl = Path(tmp) / "privacy_blocklist.txt"
            bl.write_text("# comment\nSecretClientName\nPrivateCity\n", encoding="utf-8")
            terms = load_local_blocklist(bl)
            self.assertEqual(terms, ["secretclientname", "privatecity"])

            # Detects hardcoded API key and local blocklist match (without printing raw term)
            v1 = scan_text("app/demo.py", "token = 'sk-1234567890abcdefghijklmnop'", terms)
            self.assertTrue(any("secret key" in m.lower() for m in v1))

            v2 = scan_text("docs/notes.md", "Meeting with SecretClientName tomorrow", terms)
            self.assertEqual(len(v2), 1)
            self.assertNotIn("secretclientname", v2[0].lower())

            v3 = scan_text("app/clean.py", "def add(a: int, b: int) -> int: return a + b", terms)
            self.assertEqual(v3, [])

    def test_fs_indexer_excludes_private_vault_and_training_dirs(self) -> None:
        self.assertTrue(is_sensitive_path(Path("/Users/demo/.rivo-private/rivo.db")))
        self.assertTrue(is_sensitive_path(Path("/Users/demo/project/training_data/chats.jsonl")))
        self.assertTrue(is_sensitive_path(Path("/Users/demo/project/personal_memory/id.json")))


if __name__ == "__main__":
    unittest.main()
