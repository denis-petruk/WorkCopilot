# Read-only factual research

You are executing `research-codebase` in the existing Job Automation repository. Follow `AGENTS.md` and `docs/agentic_workflow.md`. Read the specified scope and no private runtime data.

Input: feature slug, scope, checkout/base SHA, safe paths. Confirm status, route scoped factual slices to codebase-researcher. Inspect actual source/config/tests; output exact paths, line anchors, signatures, dependencies, existing behavior supported by evidence, missing evidence and baseline tests if safely run. No recommendations, design or production edits. Save `docs/features/<slug>/research.md` using template; report source gaps and stop for fresh context.

Return concise artifact paths, scope, evidence, blockers, and next permitted action. Do not claim unexecuted tools or tests.

Map the assigned acceptance IDs to existing code/test evidence as PRESENT/PARTIAL/MISSING/UNKNOWN, without design recommendations.
