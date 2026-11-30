---
name: fix-bug
description: "Minimal regression fix for Job Automation; follow approved scope, canonical project policies and five gates."
---

# Minimal regression fix

Read `AGENTS.md`, `docs/agentic_workflow.md` and `prompts/fix-bug.md` relative to repo root. Execute that canonical stage prompt.

Trace as-is behavior and contract; reproduce with failing synthetic offline test; implement minimal scoped change; demonstrate test passes and run all five gates. If cross-module contract change, route full research/design/plan. Do not alter unrelated behavior or remove tests. Report reproduction evidence and gate results.

Do not load unrelated standards or private data. The prompt is canonical; this wrapper is a repository-local workflow, not an externally installed skill.
