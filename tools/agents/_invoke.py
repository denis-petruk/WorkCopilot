#!/usr/bin/env python3
"""Invoke one independent development agent declared under .agents/agents/.

Each executable in this directory dispatches one role into a fresh,
non-interactive Codex session. The role markdown is canonical; the matching
.codex/agents/<role>.toml registration supplies the sandbox mode and reasoning
effort.
"""

from __future__ import annotations

import argparse
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROLES_DIR = ROOT / ".agents" / "agents"
REGISTRY_DIR = ROOT / ".codex" / "agents"
PROJECT_CONTRACT = ROOT / "AGENTS.md"

PRIVATE_PARTS = {
    ".browser_profile",
    ".cache",
    ".venv",
    "credentials",
    "data",
    "node_modules",
    "output",
    "resumes",
    "runs",
}
PRIVATE_SUFFIXES = {".db", ".key", ".p12", ".pem", ".pfx", ".sqlite", ".sqlite3"}
WRITE_TOOLS = {"edit_file", "write_file"}
MAX_STANDARDS = 3
SANDBOX_MODES = {"read-only", "workspace-write", "danger-full-access"}


class InvocationError(RuntimeError):
    """A usage, configuration or safety error that stops the dispatch."""


@dataclass(frozen=True)
class Role:
    name: str
    description: str
    tools: frozenset[str]
    body: str
    sandbox: str
    effort: str | None


def read_frontmatter(path: Path) -> tuple[dict[str, str], str]:
    """Return simple key/value frontmatter and the markdown body."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise InvocationError(f"{path.relative_to(ROOT)}: missing frontmatter")
    closing = text.find("\n---\n", 4)
    if closing == -1:
        raise InvocationError(f"{path.relative_to(ROOT)}: unterminated frontmatter")

    meta: dict[str, str] = {}
    for line in text[4:closing].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition(":")
        if not separator:
            raise InvocationError(f"{path.relative_to(ROOT)}: invalid frontmatter line {line!r}")
        meta[key.strip()] = value.strip()
    return meta, text[closing + 5 :]


def load_role(role_name: str) -> Role:
    """Load the canonical role and cross-check its Codex registration."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", role_name):
        raise InvocationError(f"invalid role name {role_name!r}")

    role_path = ROLES_DIR / f"{role_name}.md"
    if not role_path.is_file():
        available = ", ".join(sorted(path.stem for path in ROLES_DIR.glob("*.md")))
        raise InvocationError(f"unknown role {role_name!r}; available: {available}")

    meta, body = read_frontmatter(role_path)
    if meta.get("name") != role_name:
        raise InvocationError(
            f"{role_path.relative_to(ROOT)}: name {meta.get('name')!r} does not match filename"
        )
    description = meta.get("description", "").strip().strip("\"'")
    if not description:
        raise InvocationError(f"{role_path.relative_to(ROOT)}: missing description")
    tools = frozenset(re.findall(r"[\w.-]+", meta.get("tools", "")))

    registry_path = REGISTRY_DIR / f"{role_name}.toml"
    if not registry_path.is_file():
        raise InvocationError(
            f"no Codex registration at {registry_path.relative_to(ROOT)}; add sandbox_mode there"
        )
    with registry_path.open("rb") as handle:
        registry = tomllib.load(handle)

    sandbox = registry.get("sandbox_mode")
    if sandbox not in SANDBOX_MODES:
        raise InvocationError(f"{registry_path.relative_to(ROOT)}: invalid sandbox_mode {sandbox!r}")
    if sandbox == "danger-full-access":
        raise InvocationError("refusing danger-full-access; repository agents must stay sandboxed")

    writes = bool(WRITE_TOOLS & tools)
    if writes and sandbox == "read-only":
        raise InvocationError(
            f"{role_name}: role declares write tools but {registry_path.relative_to(ROOT)} is read-only"
        )
    if not writes and sandbox == "workspace-write":
        raise InvocationError(
            f"{role_name}: workspace-write registration but the role declares no write tools"
        )

    effort = registry.get("model_reasoning_effort")
    return Role(
        name=role_name,
        description=description,
        tools=tools,
        body=body.strip(),
        sandbox=sandbox,
        effort=str(effort) if effort else None,
    )


def resolve_input(raw_path: str, label: str, *, must_exist: bool = True) -> Path:
    """Resolve a path inside the repository and reject private data."""
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    candidate = candidate.resolve()
    try:
        relative = candidate.relative_to(ROOT)
    except ValueError:
        raise InvocationError(f"{label} {raw_path!r} is outside the repository") from None

    parts = relative.parts
    if any(part in PRIVATE_PARTS for part in parts) or any(
        part.startswith(".env") for part in parts
    ):
        raise InvocationError(f"{label} {raw_path!r} points at private runtime data")
    if candidate.suffix.lower() in PRIVATE_SUFFIXES:
        raise InvocationError(f"{label} {raw_path!r} is a private data file type")
    if must_exist and not candidate.is_file():
        raise InvocationError(f"{label} {raw_path!r} is not a file")
    if not must_exist and candidate.is_dir():
        raise InvocationError(f"{label} {raw_path!r} is a directory")
    return candidate


def format_file(path: Path) -> str:
    return f"### `{path.relative_to(ROOT)}`\n\n{path.read_text(encoding='utf-8').strip()}\n"


def build_prompt(role: Role, packet: Path | None, standards: list[Path], acceptance: str | None) -> str:
    """Compose a self-contained, fresh-context dispatch prompt."""
    contract = PROJECT_CONTRACT.read_text(encoding="utf-8").strip()
    read_only = role.sandbox == "read-only"

    packet_text = (
        format_file(packet)
        if packet
        else (
            "No task packet supplied. Stop and report BLOCKED if the scope is "
            "not explicit in this prompt."
        )
    )
    standards_text = (
        "\n".join(format_file(path) for path in standards)
        if standards
        else "No standards supplied."
    )
    acceptance_text = (
        f"`{acceptance}`" if acceptance else "Not supplied by the dispatcher; use the packet."
    )

    sections = [
        "# Independent agent dispatch",
        f"You are `{role.name}` — {role.description}",
        (
            "You are running in a fresh, independent context. Do not assume access to the "
            "coordinator's conversation, prior agent output or unstated decisions."
        ),
        "## Canonical role",
        role.body,
        "## Project contract — `AGENTS.md`",
        contract,
        "## Assigned task packet",
        packet_text,
        f"## Applicable standards ({len(standards)} of at most {MAX_STANDARDS})",
        standards_text,
        "## Acceptance IDs",
        acceptance_text,
        "## Execution contract",
        f"- Repository root is the current working directory. Sandbox: `{role.sandbox}`.",
    ]
    if read_only:
        sections.append("- This role is read-only: do not edit, create or delete repository files.")
    sections.extend(
        [
            (
                "- Never read or export `.env`, `credentials/`, `data/`, `resumes/`, "
                "`output/`, `runs/`, browser profiles, caches, mailboxes or raw logs. "
                "Use synthetic fixtures only."
            ),
            (
                "- No live application or employer action, account change, credential read, "
                "dependency install, external publish, commit or push unless the task packet "
                "explicitly authorizes a scoped local commit."
            ),
            (
                "- Read only the assigned files, the packet, these standards and narrowly "
                "required policy sections."
            ),
            (
                "- Report actual commands, exit codes and `path:line` evidence. Never invent "
                "tool, test or review results; mark `BLOCKED` with the missing prerequisite "
                "instead."
            ),
            (
                "- Finish with the receipt required by the canonical role: task/phase, files "
                "and evidence, result, blockers and next permitted action."
            ),
        ]
    )
    return "\n\n".join(section.rstrip() for section in sections if section.strip()) + "\n"


def build_parser(prog: str, forced_role: str | None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Invoke an independent Job Automation development agent in a fresh Codex session.",
    )
    if forced_role is None:
        parser.add_argument("role", nargs="?", help="role name from .agents/agents/")
    parser.add_argument("--list", action="store_true", help="list the available independent agents")
    parser.add_argument("--packet", help="task packet markdown inside the repository")
    parser.add_argument(
        "--standard",
        action="append",
        default=[],
        metavar="PATH",
        help=f"applicable standard (repeat up to {MAX_STANDARDS} times)",
    )
    parser.add_argument("--acceptance", help="comma-separated acceptance IDs, for example AC01,AC29")
    parser.add_argument("--output", help="write the agent's final message to this repository path")
    parser.add_argument("--json", action="store_true", help="pass --json through to codex exec")
    parser.add_argument("--dry-run", action="store_true", help="print the composed prompt without invoking Codex")
    parser.add_argument("--timeout", type=float, help="kill the dispatch after this many seconds")
    parser.add_argument("--codex", default="codex", help="Codex executable (default: codex)")
    return parser


def list_roles() -> int:
    rows = []
    invalid = False
    for role_path in sorted(ROLES_DIR.glob("*.md")):
        try:
            role = load_role(role_path.stem)
        except InvocationError as error:
            print(f"{role_path.stem:<20} INVALID              {error}", file=sys.stderr)
            invalid = True
            continue
        effort = role.effort or "-"
        rows.append(f"{role.name:<20} {role.sandbox:<16} {effort:<6} {role.description}")
    print("Independent agents under .agents/agents/ (invoked via .codex/agents/):")
    print(f"{'ROLE':<20} {'SANDBOX':<16} {'EFFORT':<6} DESCRIPTION")
    for row in rows:
        print(row)
    return 2 if invalid else 0


def main(argv: list[str] | None = None, *, forced_role: str | None = None) -> int:
    prog = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else "invoke-agent"
    parser = build_parser(prog, forced_role)
    args = parser.parse_args(argv)

    if args.list:
        return list_roles()

    requested_role = getattr(args, "role", None)
    role_name = forced_role or requested_role
    if not role_name:
        parser.error("a role is required unless --list is used")
    if forced_role and requested_role and requested_role != forced_role:
        parser.error(f"{prog} only invokes {forced_role!r}, not {requested_role!r}")

    try:
        role = load_role(role_name)
        if len(args.standard) > MAX_STANDARDS:
            raise InvocationError(
                f"at most {MAX_STANDARDS} standards may be loaded; got {len(args.standard)}"
            )
        packet = resolve_input(args.packet, "--packet") if args.packet else None
        standards = [resolve_input(path, "--standard") for path in args.standard]
        output = (
            resolve_input(args.output, "--output", must_exist=False) if args.output else None
        )
        acceptance = args.acceptance.replace("\n", " ") if args.acceptance else None
        prompt = build_prompt(role, packet, standards, acceptance)
    except InvocationError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    command = [
        args.codex,
        "exec",
        "-C",
        str(ROOT),
        "--sandbox",
        role.sandbox,
        "--skip-git-repo-check",
        "--ephemeral",
        "--color",
        "never",
    ]
    if role.effort:
        command.extend(["-c", f'model_reasoning_effort="{role.effort}"'])
    if args.json:
        command.append("--json")
    if output:
        command.extend(["-o", str(output)])
    command.append("-")

    if args.dry_run:
        print(f"$ {shlex.join(command)}", file=sys.stderr)
        print(prompt, end="")
        return 0

    if output:
        output.parent.mkdir(parents=True, exist_ok=True)

    if shutil.which(args.codex) is None and not Path(args.codex).is_file():
        print(
            f"error: Codex CLI {args.codex!r} not found; install it or pass --codex PATH",
            file=sys.stderr,
        )
        return 127

    print(f"dispatching {role.name} in a fresh {role.sandbox} Codex context", file=sys.stderr)
    try:
        completed = subprocess.run(
            command,
            input=prompt,
            text=True,
            cwd=ROOT,
            timeout=args.timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"error: {role.name} timed out after {args.timeout:g}s", file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        print(f"error: {role.name} interrupted", file=sys.stderr)
        return 130
    return completed.returncode


def main_for(role_name: str, argv: list[str] | None = None) -> int:
    """Entry point used by the per-role executables."""
    return main(argv, forced_role=role_name)


if __name__ == "__main__":
    sys.exit(main())
