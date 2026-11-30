---
name: run-quality-gates
description: "Five-gate verification for Job Automation; follow approved scope, canonical project policies and five gates."
---

# Five-gate verification

Read `AGENTS.md`, `docs/agentic_workflow.md` and `prompts/05-verify.md` relative to repo root. Execute that canonical stage prompt.

Input: actual scoped diff, phase and design references. Run compileall, pytest, Ruff individually, record exact exit statuses. For frontend run typecheck/lint/test/build. Invoke independent architecture and security reviews; include Git privacy/staged-path audit. Status PASS/FAIL/BLOCKED, actual findings with path:line, evidence paths. No code edits, no fabricated results, no hiding baseline failures. Gate 4/5 unavailable: disclose inline review or BLOCKED. All five pass required for completion. See testing standard.

Do not load unrelated standards or private data. The prompt is canonical; this wrapper is a repository-local workflow, not an externally installed skill.
