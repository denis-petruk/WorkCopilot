#!/usr/bin/env python3
"""Guard against accidents in this public repo. It is not a sandbox.

It reads command text and file paths, so a script, variable, alias or unusual quoting gets around it.

Two uses:
  guard.py                        Claude Code PreToolUse hook (JSON on stdin)
  guard.py --check [--base REF]   CI check of tracked files, and of skip markers added since REF
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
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
STAGE_HELP = "Broad staging can pick up private files. Stage the files by name: git add path/to/file."
FORCE_HELP = "Force pushing rewrites shared history. Add a new commit, or ask the owner to do it."
MAIN_HELP = "Pushing to main is not allowed. Push your branch and open a draft PR."
VERIFY_HELP = "--no-verify skips the checks. Fix what the hook reports instead."


def private_reason(path: str, root: Path, cwd: Path, bare_dirs: bool = True) -> str | None:
    """Why `path` is private, or None. With bare_dirs off, a lone word like "data" counts only if it is a folder."""
    name = os.path.basename(path.rstrip("/"))
    env = name == ".env" or name.startswith(".env.") or (name.startswith(".env") and any(c in name for c in "*?["))
    if (env and name != ".env.example") or DATABASE.search(name) or KEY_FILE.search(name):
        return f"'{path}' {PRIVATE_HELP}"
    full = Path(os.path.normpath(cwd / os.path.expanduser(path)))
    if full.is_relative_to(root):
        parts = full.relative_to(root).parts
        if parts and parts[0] in PRIVATE_DIRS and (bare_dirs or "/" in path or (root / parts[0]).is_dir()):
            return f"'{path}' {PRIVATE_HELP}"
    return None


# ---- Bash commands ---------------------------------------------------------------------------------------------

HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1([^\n]*)\n.*?^[ \t]*\2[ \t]*$", re.DOTALL | re.MULTILINE)
SEPARATORS = set(";&|()")
WRAPPERS = {"sudo", "env", "command", "time", "nohup", "nice", "timeout", "xargs", "exec", "then", "do", "else", "!"}
NAMES_ONLY = {"echo", "printf", "ls", "find", "test", "[", "stat"}  # they never show or change file contents
PATTERN_FIRST = {"grep", "egrep", "fgrep", "rg", "sed", "awk", "jq"}  # first plain argument is not a path


def split_commands(text: str) -> list[list[str]]:
    """Split a shell line into simple commands. Heredoc bodies are dropped, so commit messages are not scanned."""
    text = HEREDOC.sub(r"\3", text).replace("\\\n", " ")
    out, quote, i = [], "", 0
    while i < len(text):
        char = text[i]
        if char == "\\" and quote != "'":
            out.append(text[i : i + 2])
            i += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in "\n`":
            char = ";"
        elif char == "#" and (i == 0 or text[i - 1] in " \t\n;"):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        out.append(char)
        i += 1
    lexer = shlex.shlex("".join(out), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:  # unbalanced quotes: fall back to a rough split
        tokens = "".join(out).split()
    commands: list[list[str]] = [[]]
    for token in tokens:
        if set(token) <= SEPARATORS:
            commands.append([])
        else:
            commands[-1].append(token)
    return [c for c in commands if c]


def short_flags(args: list[str], takes_value: str) -> tuple[str, list[str], list[str]]:
    """Return (short flag letters, long flags, positional args), skipping the values of options that take one."""
    letters, longs, rest = "", [], []
    items = iter(args)
    for arg in items:
        if arg == "--":
            rest.extend(items)
        elif arg.startswith("--"):
            longs.append(arg.split("=")[0])
            if arg in ("--message", "--file", "--author", "--date", "--template", "--push-option", "--repo"):
                next(items, None)
        elif arg.startswith("-") and len(arg) > 1:
            for pos, letter in enumerate(arg[1:], 1):
                letters += letter
                if letter in takes_value:
                    if pos == len(arg) - 1:
                        next(items, None)
                    break
        else:
            rest.append(arg)
    return letters, longs, rest


def current_branch(cwd: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), "symbolic-ref", "--quiet", "--short", "HEAD"], capture_output=True, text=True
    )
    return result.stdout.strip()


def check_git(args: list[str], root: Path, cwd: Path) -> str | None:
    while args and args[0].startswith("-"):  # global options before the subcommand
        option = args.pop(0)
        if option in ("-C", "-c") and args:
            value = args.pop(0)
            if option == "-C":
                cwd = cwd / value
    if not args:
        return None
    sub, args = args[0], args[1:]
    letters, longs, rest = short_flags(args, {"commit": "mFCct", "push": "o"}.get(sub, ""))
    if "--no-verify" in longs or (sub == "commit" and "n" in letters):
        return VERIFY_HELP
    if sub in ("add", "stage"):
        everything = {".", "./", ":/", "*", "..", str(root), f"{root}/"}
        if "A" in letters or "--all" in longs or everything & set(rest) or (("u" in letters) and not rest):
            return STAGE_HELP
    if sub == "commit" and ("a" in letters or "--all" in longs):
        return STAGE_HELP
    if sub == "push":
        forced = "f" in letters or {"--force", "--force-with-lease", "--mirror"} & set(longs)
        if forced or any(r.startswith("+") for r in rest):
            return FORCE_HELP
        if {"--all", "--branches"} & set(longs):
            return MAIN_HELP
        refs = rest[1:]
        if any(r.split(":")[-1] in ("main", "refs/heads/main") for r in refs):
            return MAIN_HELP
        if (not refs or {"HEAD", "@"} & set(refs)) and current_branch(cwd) == "main":
            return MAIN_HELP
        return None
    if sub in ("status", "check-ignore", "ls-files", "reset") or (sub == "rm" and "--cached" in longs):
        return None
    if sub == "grep":
        rest = rest[1:]
    for arg in rest:
        reason = private_reason(arg.split(":", 1)[-1], root, cwd, bare_dirs=False)
        if reason:
            return reason
    return None


def check_bash(text: str, root: Path, cwd: Path) -> str | None:
    for words in split_commands(text):
        for i, word in enumerate(words[:-1]):  # redirections read or write a file whatever the command is
            if word and set(word) <= {"<", ">"} and word != "<<":
                reason = private_reason(words[i + 1], root, cwd, bare_dirs=False)
                if reason:
                    return reason
        while words and (
            re.match(r"^[A-Za-z_]\w*=", words[0])
            or os.path.basename(words[0]) in WRAPPERS
            or words[0].startswith("-")
            or words[0].isdigit()
        ):
            words = words[1:]
        if not words:
            continue
        program, args = os.path.basename(words[0]), words[1:]
        if program == "cd" and args:
            cwd = Path(os.path.normpath(cwd / os.path.expanduser(args[0])))
            continue
        if program in ("bash", "sh", "zsh", "eval"):
            flag = next((i for i, a in enumerate(args) if a.startswith("-") and a.endswith("c")), None)
            inner = args[flag + 1] if flag is not None and args[flag + 1 :] else ""
            inner = " ".join(args) if program == "eval" else inner
            reason = check_bash(inner, root, cwd) if inner else None
        elif program == "git":
            reason = check_git(list(args), root, cwd)
        elif program in NAMES_ONLY:
            continue
        else:
            reason = None
            if program in PATTERN_FIRST and not {"-e", "-f"} & set(args):
                pattern = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
                args = args if pattern is None else args[:pattern] + args[pattern + 1 :]
            for arg in args:
                value = arg.split("=", 1)[-1].lstrip("@")
                reason = reason or private_reason(value, root, cwd, bare_dirs=False)
        if reason:
            return reason
    return None


def check_tool(event: dict, root: Path) -> str | None:
    tool, data = event.get("tool_name", ""), event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or root)
    if tool == "Bash":
        return check_bash(data.get("command", ""), root, cwd)
    keys = ("file_path", "notebook_path", "path", "glob") if tool == "Grep" else ("file_path", "notebook_path")
    for key in keys:
        if data.get(key):
            reason = private_reason(data[key], root, cwd)
            if reason:
                return reason
    return None


def run_hook() -> int:
    event = json.load(sys.stdin)
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or ".").resolve()
    reason = check_tool(event, root)
    if reason:
        decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
        print(json.dumps({"hookSpecificOutput": decision}))
    return 0


# ---- CI check --------------------------------------------------------------------------------------------------


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)
    return result.stdout.decode("utf-8", errors="replace")


def tracked_problems(root: Path) -> list[str]:
    problems = []
    for name in filter(None, git(root, "ls-files", "-z").split("\0")):
        if private_reason(name, root, root):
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
    raise SystemExit(f"guard: cannot find base '{base}' or origin/main. Fetch full history (fetch-depth: 0).")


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
        print(f"guard: {problem}")
    if not problems:
        print("guard: ok")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="check tracked files")
    parser.add_argument("--base", help="with --check, also reject skip/xfail markers added since this ref")
    args = parser.parse_args()
    if not args.check:
        return run_hook()
    return run_check(Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip()), args.base)


if __name__ == "__main__":
    sys.exit(main())
