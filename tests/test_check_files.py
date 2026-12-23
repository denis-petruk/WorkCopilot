"""The check that keeps private files, credentials and skipped tests out of the public repo."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).parents[1] / "tools/check_files.py"
MARK, SKIP = "pytest.mark." + "xfail", "pytest." + "skip"  # split, so the check does not flag this file


def git(root: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    command = ["git", "-C", str(root), *identity, *args]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


class RepoCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        git(self.root, "init", "-q", "-b", "work")


class CheckTests(RepoCase):
    def commit(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        git(self.root, "add", "-f", name)
        git(self.root, "commit", "-qm", name)

    def check(self, *args: str) -> tuple[int, str]:
        result = subprocess.run([sys.executable, str(CHECK), *args], cwd=self.root, capture_output=True, text=True)
        return result.returncode, result.stdout + result.stderr

    def test_clean_repo_passes(self) -> None:
        self.commit(".env.example", "NVIDIA_API_KEY=\n")
        self.assertEqual(self.check()[0], 0)

    def test_tracked_private_files_and_credentials_fail(self) -> None:
        fake = "nvapi-" + "x" * 30
        for name in (".env", "data/a.json", "cv.pdf", "cv.docx", "app.db", "id.key"):
            self.commit(name, "synthetic\n")
        self.commit("src/a.py", f"KEY = '{fake}'\n")
        code, output = self.check()
        self.assertEqual(code, 1)
        for name in (".env", "data/a.json", "cv.pdf", "cv.docx", "app.db", "id.key", "src/a.py:1"):
            self.assertIn(f"{name}:", output)
        self.assertNotIn(fake, output)

    def test_added_skip_markers_fail(self) -> None:
        self.commit("tests/test_a.py", "def test_a(): pass\n")
        base = git(self.root, "rev-parse", "HEAD")
        self.assertEqual(self.check("--base", base)[0], 0)
        self.commit("tests/test_a.py", f"import pytest\n\n@{MARK}\ndef test_a(): pass\n")
        self.assertEqual(self.check("--base", base)[0], 1)
        self.assertEqual(self.check()[0], 0)

    def test_unknown_base_falls_back_to_origin_main_or_fails(self) -> None:
        self.commit("tests/test_a.py", "def test_a(): pass\n")
        self.assertNotEqual(self.check("--base", "0" * 40)[0], 0)
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(self.check("--base", "0" * 40)[0], 0)
        self.commit("tests/test_b.py", f"import pytest\n{SKIP}('x', allow_module_level=True)\n")
        self.assertEqual(self.check("--base", "0" * 40)[0], 1)
