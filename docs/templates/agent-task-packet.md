# Agent task packet — copy only relevant fields into each fresh session

- Feature slug / phase / role:
- Actual checkout root, branch, base SHA and dirty-tree restrictions:
- Task mode: RESEARCH (read-only source) / DESIGN (docs only) / PLAN (docs only) / IMPLEMENT (approved paths) / VERIFY (read-only source):
- Desired outcome (one sentence):
- Authority: approved decision IDs Axx; approved design path and sections; approval evidence; unresolved Pxx; deferred Dxx:
- Relevant acceptance case IDs ACxx (from `docs/project/acceptance-matrix.md`):
- Inputs: precise paths, line anchors, preceding stage artifacts, normally 1–3 standards:
- Exact allowed reads and writes (including tests and docs); excluded paths; permitted temporary bridges and removal phase:
- Expected signatures / DTOs / state transitions / compatibility constraints:
- Test cases (synthetic), acceptance criteria, commands and expected statuses:
- Side-effect permissions: no live employer action, credentials, mailbox or personal data, dependency install, publish/push unless separately authorized:
- Known blockers / time and token scope / escalation trigger:

## Role-specific deliverable
Researcher: verified paths/symbols and facts, actual coverage, unknowns, no proposals. Designer: reviewed architecture and ADRs, contract + AC mapping. Planner: dependency-ordered file-scoped phases. Coder: diff scope, tests, actual command evidence, regressions, rollback. Reviewer: independent PASS/FAIL/BLOCKED, severity/path:line, AC coverage and remediation. Lead: compact handoff and persisted receipt; no code during research/design/plan.

## Handoff receipt
`task_id | role | base_sha | paths | decision_ids | acceptance_ids | artifacts | exact commands/exit codes | verdict | blockers | next permitted action`

No fictitious spawned roles, no invented tool commands, no test results inferred from a prior run. If a reviewer cannot be independently dispatched, report it; inline review is not independent and cannot satisfy a gate that requires independent review unless explicitly approved as an exception.
