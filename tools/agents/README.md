# Independent agent invocation tools

One executable per role declared in `.agents/agents/`. Each invocation starts a
fresh, ephemeral `codex exec` context containing the canonical role markdown,
`AGENTS.md`, an optional task packet and up to three standards. The matching
`.codex/agents/<role>.toml` registration supplies the sandbox mode and reasoning
effort; a role that declares write tools cannot run read-only and vice versa.

| Tool | Role | Sandbox |
|---|---|---|
| `codebase-researcher` | Stage 1 factual research | read-only |
| `phase-coder` | One approved implementation phase | workspace-write |
| `arch-reviewer` | Gate 4 architecture review | read-only |
| `security-reviewer` | Gate 5 security/privacy review | read-only |
| `gate-runner` | Compile, pytest and Ruff evidence | read-only |
| `frontend-designer` | Scoped UI changes | workspace-write |

## Usage

Run from the repository root:

```sh
# Compose and inspect a dispatch without invoking Codex
tools/agents/codebase-researcher --dry-run \
  --packet docs/templates/agent-task-packet.md

# Run a read-only research slice
tools/agents/codebase-researcher \
  --packet docs/features/<slug>/agent-packets/research-persistence.md

# Run one approved phase with two standards
tools/agents/phase-coder \
  --packet docs/features/<slug>/agent-packets/phase-03.md \
  --standard standards/coding-style.md \
  --standard standards/testing-standards.md

# Independently verify the actual diff
tools/agents/gate-runner --packet docs/features/<slug>/agent-packets/verify.md
tools/agents/arch-reviewer --packet docs/features/<slug>/agent-packets/verify.md
tools/agents/security-reviewer --packet docs/features/<slug>/agent-packets/verify.md
```

The dispatcher can also be called directly for any future role:

```sh
python3 tools/agents/_invoke.py --list
python3 tools/agents/_invoke.py <role> --dry-run
python3 tools/agents/_invoke.py <role> --packet PATH
```

Useful options: `--acceptance AC01,AC29`, `--output docs/features/<slug>/receipts/<role>.md`,
`--json`, `--timeout SECONDS`, `--codex PATH`.

## Safety boundaries

- `--packet`, `--standard` and `--output` must resolve inside the repository.
  `.env*`, `credentials/`, `data/`, `resumes/`, `output/`, `runs/`, `.cache/`,
  browser profiles and private key/database files are rejected.
- `danger-full-access` is refused; the sandbox comes from the role's Codex
  registration and cannot be escalated by a flag.
- At most three standards are loaded, matching the progressive-context rule.
- The tools never authorize live applications, credential reads, dependency
  installs, commits or pushes. The task packet must carry any explicit scope.
- Each call is a new `--ephemeral` session: no chat history is shared with the
  coordinator or sibling agents.

Requires the Codex CLI on `PATH` (`codex exec`) and an authenticated login.
Exit codes: `0` success, non-zero Codex failure, `2` usage/configuration error,
`124` timeout, `127` Codex not found.

## Adding a role

1. Add `.agents/agents/<name>.md` with frontmatter (`name`, `description`,
   `tools`) and the canonical instructions.
2. Add `.codex/agents/<name>.toml` with `sandbox_mode` and
   `model_reasoning_effort`.
3. Add a five-line executable `tools/agents/<name>` that calls
   `main_for("<name>")`, or invoke it through `_invoke.py <name>`.
