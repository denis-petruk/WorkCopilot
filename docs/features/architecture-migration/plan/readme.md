# Implementation plan: architecture-migration

**Status:** APPROVED — Gate 2 owner approval recorded 2026-11-29.
**Approved architecture:** [`../architecture.md`](../architecture.md) — Gate 1 approved 2026-11-29; P01–P08 ratified, ADR-01–ADR-15 accepted.
**Base SHA:** unavailable. `job_automation/` is not a Git repository; `git rev-parse HEAD` fails and no branch/SHA/commit evidence exists. Every phase receipt must record this limitation and must not claim a commit.
**Gate 2 approval evidence:** owner instruction “approving this plan” in the Freebuff session on 2026-11-29; receipt in §8.
**Execution mode:** approved for sequential execution, one phase per fresh context. Phase 1 may start; every later phase starts only after its prerequisites return a PASS receipt. No sibling-phase reads unless a dependency requires them.

## 1. Plan decisions that Gate 2 must approve

These are sequencing or tree-level clarifications of the approved design, not new product behavior. Gate 2 approval covers them explicitly; any change after approval requires a recorded amendment.

| ID | Decision | Why |
|---|---|---|
| PD-01 | Do **not** re-export the target `Candidate` from legacy `src/domain/candidate.py` in phase 2. Legacy models stay untouched until a behavior-preserving move is actually cut over (phases 5–8). | The target Candidate is schema v2 with `Employment`/`Position` and `CandidateSkill`; re-exporting it would break the preserved 380-test legacy baseline. §4.4 requires a shim only where old callers keep working. |
| PD-02 | `skills/resolver.py` owns presence, coverage, gaps and dated years; `matching/policy.py` owns `scoring-v1`. The pure resolver accepts a `ScoringPolicy` protocol supplied by matching, so `skills` never imports `matching`. | §5.3 returns a score but §2.3 forbids `skills → matching`; dependency injection keeps the approved weights and thresholds while avoiding a cycle. |
| PD-03 | Add `infrastructure/scraping/jobspy.py` (JobSpy adapter) and, in phase 9 only, `infrastructure/notion/` (optional Notion adapter). | §4.1 omits these adapters although the `JobBoardScraper` and optional Notion contracts require them. No behavior change. |
| PD-04 | Phase 1 resolves the manifest conflict by changing `mcp>=1.0.0,<2.0` to `mcp>=2.3.0,<3.0.0` and adds `job_automation*` to the setuptools package include. Phase 4 adds `pydantic-settings`. | `fastmcp>=4.2.0,<5.0` requires `mcp>=2.3,<3`; a clean install is impossible otherwise. The current environment already runs fastmcp 4.2.6 + mcp 2.3.0 and 380 tests pass. |
| PD-05 | Remove the `< 0.15 s` wall-clock assertion from `tests/test_architecture_boundaries.py`; keep the import/config assertions. | Observed 0.1707 s once and a passing 2.81 s suite run later; a machine-speed bound is not a correctness gate and performance is deferred to D01. The failing test is recorded, not waived. |
| PD-06 | Phase 8 produces `legacy-removal-inventory.md`; phase 9 executes only that owner-reviewed inventory. | Prevents blind deletion of 44 legacy modules and 28 test files without Git rollback. |
| PD-07 | Phase 3 repositories accept an explicit `db_path`; `AppSettings.data_root` wiring lands in phase 4/8. | Keeps phase 3 free of a settings dependency and guarantees no repository-local database. |
| PD-08 | `acceptance-receipt.md` is created in phase 1 with all 49 cases PENDING, and each phase updates its rows. | Traceability must accumulate during execution, not be reconstructed at the end. |
| PD-09 | `AppSettings` declares `web_port: int = 8765` and `test_lane: bool = False` compatibility fields. | The existing process reads `JOB_AGENT_WEB_PORT` and `JOB_AGENT_TEST_LANE`; with `env_prefix="JOB_AGENT_"` and `extra="forbid"` those documented names would otherwise fail startup. |
| PD-10 | Add a narrow `AccountAuthPort` for own-account sign-in/create/verification, separate from `BrowserPort` and reachable only while the BlockerPolicy is handling an auth screen. | §5.6 gives `BrowserPort` no submit method but AC33/A14 requires supported own-account auth and email/SMS verification. Auth submit is not job-application submission; the no-submit guard must distinguish them explicitly. |
| PD-11 | Put `LLMPort`, `LLMRequest`, `LLMResult` and `LLMPriority` in `shared/llm.py`; `infrastructure/llm/gateway.py` implements the port. | Use cases such as tailoring must depend on the port without importing infrastructure (§4.3). |
| PD-12 | Do not add per-subsystem runtime persistence flags. Legacy stays the only runtime path until the single phase-9 cutover. | §13 phase 3 mentions flags, but the plan never mixes legacy and SQLite authority, so a flag would add a stale-read failure mode without enabling any tested state. Pre-cutover rollback is simply the untouched legacy path; post-cutover rollback is a compatible code version against the current database (§8.5). |

## 2. Phase sequence and dependency graph

```mermaid
flowchart LR
  P1[1 Baseline] --> P2[2 Candidate/skills]
  P2 --> P3[3 SQLite/Keychain]
  P2 --> P4[4 Settings/LLM gateway]
  P3 --> P5[5 Discovery/matching]
  P4 --> P5
  P5 --> P6[6 Tailoring]
  P3 --> P7[7 Applications/batch]
  P5 --> P7
  P6 --> P7
  P7 --> P8[8 Composition/API/UI]
  P8 --> P9[9 Integration/removal]
```

| Phase | Depends on | Goal | Owned paths (summary) | Status |
|---|---|---|---|---|
| 1 | none | Repair baseline, manifest, target package scaffold and bridge test | `pyproject.toml`, `.gitignore`, 2 existing tests, `src/job_automation/__init__.py`, `tests/test_architecture_target.py` | IMPLEMENTED — Gates 1–3 PASS; Gates 4–5 BLOCKED (2026-11-30) |
| 2 | 1 | Candidate/skills domain contracts and pure resolver | `src/job_automation/{shared,skills,candidate}/`, 2 new tests | APPROVED — ready to execute |
| 3 | 2 | SQLite v1, repositories, CAS, artifacts, Keychain, owner-run importer | `src/job_automation/infrastructure/{sqlite,keychain,fs}/`, 4 new tests | APPROVED — ready to execute |
| 4 | 1, 2 | AppSettings, LLM gateway/queue, Ollama adapter | `src/job_automation/config.py`, `infrastructure/llm/`, 3 new tests | APPROVED — ready to execute |
| 5 | 2, 3, 4 | Job identity/discovery, `scoring-v1`, qualification decisions | `src/job_automation/{jobs,matching}/`, `infrastructure/scraping/`, 3 new tests | APPROVED — ready to execute |
| 6 | 4, 5 | TailoringGraph, quality parity, rendering, artifacts | `src/job_automation/tailoring/`, `infrastructure/render/`, 4 new tests | APPROVED — ready to execute |
| 7 | 3, 5, 6 | ApplicationGraph, BlockerPolicy, two workers, shared batch, attempts | `src/job_automation/{applications,orchestration}/`, browser/mail adapters, 6 new tests | APPROVED — ready to execute |
| 8 | 7 | Bootstrap, EventBus, target REST/SSE, logging, two-worker UI, Electron | `src/job_automation/{bootstrap.py,presentation}/`, `orchestration/run_manager.py`, `frontend/` | APPROVED — ready to execute |
| 9 | 8 | Report/analyzer, Notion, entry-point cutover, bridge/legacy removal | `pyproject.toml`, `presentation/web_api.py`, legacy packages, final tests/docs | APPROVED — ready to execute |

Integration is sequential by default. Phases 3 and 4 are disjoint after phase 2 and may run in parallel **only** in separate worktrees with a recorded integration step that re-runs the full suite on the combined tree. No other phase is parallelizable. Every phase starts from the previous phase's PASS receipt.

## 3. Cross-phase invariants

1. **Legacy remains authoritative until phase 9.** No legacy JSON file, vault, résumé, browser profile or historical feature document is deleted, rewritten or moved. The only exception is phase 9 after the inventory precondition is met.
2. **New production code lives only under `src/job_automation/`** until phase 9. Legacy `src/domain|application|infrastructure|persistence|presentation` files are modified only where a phase lists them explicitly.
3. **Target → legacy imports are forbidden.** Legacy → target imports are allowed only through the `LEGACY_TO_TARGET_BRIDGES` allowlist in `tests/test_architecture_target.py`; the allowlist is empty in phase 1 and grows only with a phase that records the bridge and its removal phase.
4. **No submit capability.** No target module adds a method or route named submit/click-final/evaluate/shell. `verify_submission_evidence()` is read-only. The existing `test_no_submit_capability_surface` guard is extended to `src/job_automation`.
5. **Synthetic data only.** Tests use `tmp_path`, fake ATS, fake LLM, fake Keychain and generated PDFs. No `.env`, Keychain value, real résumé, real application, mailbox, ATS session or Ollama server is read or contacted. No live model call is a gate.
6. **Exact allowlists.** A coder stops and escalates if a required change falls outside the phase's listed paths. No dependency is added except the two manifest changes in PD-04.
7. **State before event.** Any phase that writes state and emits an event commits the state first; replay must not duplicate a side effect.
8. **No Git claims.** With no repository metadata, receipts state "Git unavailable"; no commit, branch, SHA or staged-path audit is claimed. A phase that needs rollback relies on path-level reversal or an owner archive.
9. **No fabricated review.** The architecture and security/privacy gates require an independently dispatched reviewer. If one cannot be dispatched, the gate is `BLOCKED`; inline self-review is recorded as `NOT INDEPENDENT` and does not satisfy the gate unless the owner explicitly approves an exception.

## 4. Per-phase gate protocol

Run each command separately; record the exact command and exit code; never infer a pass from a previous run.

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

Frontend checks are mandatory when a phase touches `frontend/`:

```bash
cd frontend
npm run typecheck
npm run lint
npm test
npm run build
```

Gate 4 (architecture review) and Gate 5 (security/privacy review) are read-only independent reviews of the actual diff, with `path:line` findings and `PASS`/`FAIL`/`BLOCKED`. A phase cannot close on `FAIL` or `BLOCKED` and cannot advance the next phase. All five gates plus any frontend checks are recorded in `receipts/phase-NN.md`.

Baseline after phase 1 is expected to be 392 passed, 0 failed, 4 deselected (388 repaired legacy tests + 4 target architecture tests). Later phases add tests; the receipt records the actual counts, not this expectation.

## 5. Rollback and preservation

| Phase | Rollback before any runtime write | Data safety |
|---|---|---|
| 1–2 | Delete the phase's new files; restore the listed modified files; no runtime state exists. | No data touched. |
| 3 | Delete target repositories/tests and any tmp DB; legacy JSON remains authoritative and unread by agents. | Owner-run importer only; dry-run and synthetic fixtures; never run against real `data/`. |
| 4 | Remove gateway/settings and the `pydantic-settings` line; legacy `LLMClient` path untouched. | No live model calls. |
| 5–7 | Remove the phase's target modules; legacy matching/tailoring/form-filling remain the production path. | No runtime persistence flags (PD-12); legacy is the only runtime path, so no mixed authority or stale JSON read is reachable. |
| 8 | Remove target presentation/bootstrap and revert additive frontend changes; legacy API remains the entry surface. | Legacy routes, files and history unchanged. |
| 9 | Only after the inventory precondition; restore from the owner archive or a compatible code version against the current database. | Forward-only schema; never restore an older DB that would drop revisions, terminal history or `SUBMISSION_UNKNOWN` reservations (§8.5). |

After the first authoritative SQLite write, changing a flag cannot re-enable legacy JSON reads. Missing cutover evidence fails closed and startup is refused rather than serving stale JSON.

## 6. Scope exclusions

- D01 benchmark dataset and any performance claim; D02 durable checkpoints, multi-user, broker, cloud models, extra monitoring, non-macOS credential stores.
- Automated submission, LLM/MCP submit authority, auto-submit opt-out, anti-bot bypass.
- Visual redesign, new terminal UI, new product behavior not in the approved design.
- Real data, live ATS/Ollama/email/Keychain actions, external publish, push or deploy.
- Bulk rewrite of legacy modules; any deletion before phase 9's precondition.

## 7. Traceability

`acceptance-receipt.md` holds one row per AC01–AC49 with decision ID, phase, code path, test/review evidence, command/exit code and verdict. The plan assigns every case to at least one phase; a case is `PASS` only when its behavior is observed or independently reviewed. The phase files below list their cases and exact planned tests. `docs/project/acceptance-matrix.md` is updated in phase 1 to point at this plan's phase numbers; its decision text is not changed.

## 8. Plan Gate 2 receipt

**Status: APPROVED — 2026-11-29.**

Owner evidence: the owner instructed **“approving this plan”** in the Freebuff session on 2026-11-29. This approval applies to the plan as written.

Approved:

1. PD-01 … PD-12 in §1, including the `mcp` pin and packaging change in phase 1, the narrow `AccountAuthPort` in phase 7, and the single phase-9 cutover without runtime persistence flags.
2. The phase 1 allowlist and the nine phase files in this directory.
3. Electron delivery in phase 8 under P06. A later descope requires a recorded amendment and must mark AC03/AC37 Electron evidence as not claimed.
4. The phase 9 precondition: version control or a verified owner archive before any legacy deletion.
5. The five-gate protocol, including independent architecture and security/privacy reviews. Approval does not waive Gates 4–5; unavailable reviewers still produce `BLOCKED`.

Retained constraints: no live applications, ATS, email, Keychain or model calls; synthetic fixtures only; no `.env` or private runtime data; no commits or pushes (Git metadata is unavailable); no phase may skip a prerequisite PASS receipt. This approval authorizes implementation, not deletion of legacy files beyond what phase 9's precondition permits.

**Next permitted action:** start phase 1 in a fresh context with `docs/templates/agent-task-packet.md`. No production code, test, manifest or CI change was made by this approval step.
