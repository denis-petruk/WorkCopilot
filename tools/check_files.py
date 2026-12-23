#!/usr/bin/env python3
"""Fail when a private file or a credential is tracked in this public repo, or a new test is skipped.

check_files.py [--base REF]   REF: also reject skip markers added since it
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
from pathlib import Path

PRIVATE_DIRS = ("data", "resumes", "output")  # at the repository root only
DATABASE = re.compile(r"\.(db|sqlite|sqlite3)(-wal|-shm|-journal)?$", re.IGNORECASE)
KEY_FILE = re.compile(r"(\.(pem|key|p12|pfx)|^id_(rsa|ed25519|ecdsa))$", re.IGNORECASE)
DOCUMENT = re.compile(r"\.(pdf|docx)$", re.IGNORECASE)
# Token shapes of real providers. Generic "secret=..." matching would flag the test suite's fake values.
CREDENTIALS = re.compile(
    r"nvapi-[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|sk-ant-[A-Za-z0-9_-]{20,}|sk-(proj-)?[A-Za-z0-9]{32,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}"
    r"|xox[abprs]-[0-9A-Za-z-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
SKIP_MARKER = re.compile(r"\b(pytest\.(mark\.)?(skip|skipif|xfail|importorskip)|unittest\.(skip\w*|expectedFailure))\b")

PRIVATE_HELP = "is private (secrets or personal data). Use .env.example or synthetic fixtures under tests/ instead."


def private_reason(path: str) -> str | None:
    """Why a tracked `path` is private, or None."""
    name = os.path.basename(path)
    secret = (name == ".env" or name.startswith(".env.")) and name != ".env.example"
    if secret or DATABASE.search(name) or KEY_FILE.search(name) or path.split("/")[0] in PRIVATE_DIRS:
        return f"'{path}' {PRIVATE_HELP}"
    return None


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)
    return result.stdout.decode("utf-8", errors="replace")


def tracked_problems(root: Path) -> list[str]:
    problems = []
    for name in filter(None, git(root, "ls-files", "-z").split("\0")):
        if private_reason(name):
            problems.append(f"{name}: private file is tracked. Run `git rm --cached {name}` and keep it ignored.")
        elif DOCUMENT.search(name):
            problems.append(f"{name}: PDF/DOCX may hold a real résumé. Remove it and build test documents in code.")
        path = root / name
        if path.is_file() and not path.is_symlink():
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            for number, line in enumerate(lines, 1):
                if CREDENTIALS.search(line):  # the value is not printed, so CI logs do not repeat it
                    problems.append(f"{name}:{number}: looks like a credential. Revoke it, then remove it.")
    return problems


def resolve_base(root: Path, base: str) -> str:
    """A push to a new branch sends all zeros, and a force push an unknown commit: fall back to origin/main."""
    for candidate in (base, "origin/main"):
        try:
            git(root, "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}")
            return candidate
        except subprocess.CalledProcessError:
            continue
    raise SystemExit(f"check_files: cannot find base '{base}' or origin/main. Fetch full history (fetch-depth: 0).")


def skip_problems(root: Path, base: str) -> list[str]:
    ref = resolve_base(root, base)
    options = ("--unified=0", "--no-color", "--no-ext-diff")
    diff = git(root, "diff", *options, f"{ref}...HEAD", "--", "tests", "*conftest.py")
    problems, name = [], ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[4:].removeprefix("b/")
        elif line.startswith("+") and SKIP_MARKER.search(line):
            problems.append(f"{name}: adds a skip/xfail marker. Fix the test or the code, or ask the owner.")
    return problems


def run_check(root: Path, base: str | None) -> int:
    problems = tracked_problems(root) + (skip_problems(root, base) if base is not None else [])
    for problem in problems:
        print(f"check_files: {problem}")
    if not problems:
        print("check_files: ok")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--base", help="also reject skip/xfail markers added since this ref")
    root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
    return run_check(root, parser.parse_args().base)


if __name__ == "__main__":
    raise SystemExit(main())
