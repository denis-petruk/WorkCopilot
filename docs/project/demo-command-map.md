# Demo-to-repository command map

Reference: https://www.youtube.com/watch?v=7oRBHxMvWxQ. Chapter descriptions are available at https://rutube.ru/video/7fd14989735b9942ab81cea5cbc7b764/ and the detailed secondary summary at https://youtubesummary.com/summary/7oRBHxMvWxQ. The original page title was retrieved, but not the full transcript or terminal screenshots. Therefore the table maps the demonstrated stages to commands verified in the archived `job_automation/INSTRUCTIONS.md` and `.agents/skills/`. It does not claim these are the presenter's literal commands, exact prompts or tool versions.

| Demo segment | Adapted workflow invocation (Codex; verify native discovery) | Required handoff artifact | Exit condition |
|---|---|---|---|
| 27:14 Research on Go repo | `$research-codebase` / `prompts/01-research.md` | `docs/features/<slug>/research.md` | factual evidence, no source edits |
| 32:35 Design | `$design-feature` / `prompts/02-design.md` | `architecture.md`, relevant ADRs, C4/DFD/sequence/contract/test strategy | Gate 1 design review |
| 40:28 Plan | `$plan-feature` / `prompts/03-plan.md` | `plan/readme.md` and `plan/phase-N-*.md` | Gate 2 plan review |
| 45:03 Implement | `$implement-feature` / `prompts/04-implement.md` | scoped code/test diff, phase receipt | five independent quality checks |
| 49:25 Results/gates | `$run-quality-gates` / `prompts/05-verify.md` | scorecard and acceptance receipt | PASS or stop/rework |

The last row is our explicit verification workflow, not a claim that the video names a separate fifth development stage. Retain the four-stage model with verification at every implementation phase and final integration. The Go/S3/avatar example is replaced with Python/Pydantic/SQLite/LangGraph/Playwright/FastAPI/React/Electron. Existing project-specific tooling is preserved (Ruff, pytest, architecture and security reviewer, Git privacy); model routing uses capable low-cost research agents and stronger design/review agents only when actual client support is verified. Local runtime Ollama is separate from coding-agent model choices. Do not impose the demo's Claude model or a Go/other dependency.

## Copy-ready operator invocations
Use fresh sessions/isolated subagents as supported; read root `AGENTS.md` in each. These are adapted prompts, not transcripts.

```text
$research-codebase
Feature: architecture-migration. Inspect the actual checkout using safe source/config/test paths. Map current behavior and tests to approved decision IDs and acceptance cases. Produce factual research.md only; do not implement or propose fixes.
```
```text
$design-feature
Feature: architecture-migration. Use verified research.md and approved project policies. Produce C4/DFD/sequence/graph diagrams, migration contracts, ADRs, safety and test mapping. Resolve P items explicitly; stop for design review.
```
```text
$plan-feature
Feature: architecture-migration. Use the approved design. Produce small dependency-ordered phases with exact allowed files, contracts, acceptance IDs, tests, rollback and five gates. Stop for plan review.
```
```text
$implement-feature
Feature: architecture-migration. Execute only approved dependency-ready phases using isolated phase coders and independent gate/review roles. Rework failures in the same phase. Preserve the existing app and user changes. No real ATS actions, push, or unrelated edits.
```
```text
$run-quality-gates
Verify actual current diff against the approved design and assigned acceptance IDs. Run compileall, offline pytest, Ruff, architecture review and security/privacy review; add frontend checks if touched. Return actual exit codes and verdicts, no invented PASS.
```

If the active client does not recognize `$skill-name`, explicitly read the corresponding repository-local `.agents/skills/<name>/SKILL.md` and canonical prompt; do not install external skills or pretend role discovery. Existing documented CLI commands and manifest-based setup are in `INSTRUCTIONS.md`. Confirm real harness and exact version locally before claiming supported invocation.
