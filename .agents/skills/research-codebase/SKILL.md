---
name: research-codebase
description: "Read-only factual research for Job Automation; follow approved scope, canonical project policies and five gates."
---

# Read-only factual research

Read `AGENTS.md`, `docs/agentic_workflow.md` and `prompts/01-research.md` relative to repo root. Execute that canonical stage prompt.

Input: feature slug, scope, checkout/base SHA, safe paths. Confirm status, route scoped factual slices to codebase-researcher. Inspect actual source/config/tests; output exact paths, line anchors, signatures, dependencies, existing behavior supported by evidence, missing evidence and baseline tests if safely run. No recommendations, design or production edits. Save `docs/features/<slug>/research.md` using template; report source gaps and stop for fresh context.

Do not load unrelated standards or private data. The prompt is canonical; this wrapper is a repository-local workflow, not an externally installed skill.
