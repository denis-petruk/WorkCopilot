# Gate 4 architecture review handoff — `phase-01-baseline`

**Status:** awaiting an independently dispatched reviewer. **Prepared:** 2026-11-30.
**Re-pinned:** 2026-11-30 against baseline commit `69ecef56c6812c1612dcaa1ca3a04dce8a6573db` (`main`, clean worktree, 235 tracked files). These hashes supersede every earlier pin.
**Gate:** 4 of 5 (`plan/readme.md` §4). **Scope:** AC01, AC02, AC03, AC43, AC48 (phase-1 slice only).
**Why this file exists:** the phase-1 receipt records Gate 4 as `BLOCKED` because no independent architecture reviewer was available, and the inline review was `NOT INDEPENDENT` (`plan/readme.md` §3 item 9). This packet makes the review reproducible against a pinned tree and names every claim, deviation and known weakness that a fresh reviewer must adjudicate.

---

## 1. Paste-ready reviewer prompt

```text
ROLE: independent architecture reviewer (Gate 4). VERIFY only — read-only source.

Checkout: <path to job_automation>

1. Read, in this order:
   - docs/features/architecture-migration/architecture.md §4.1, §4.3, §4.4, §12, §13, §15.2
   - docs/features/architecture-migration/plan/readme.md §1 (PD-04, PD-05, PD-08), §3–§4
   - docs/features/architecture-migration/plan/phase-01-baseline.md
   - docs/features/architecture-migration/receipts/phase-01.md
   - this file (plan/phase-01-gate4-handoff.md), especially §3 pinned hashes and §5 claims
2. Preflight: verify every SHA-256 in §3. If a code/config hash differs, stop and
   return "BLOCKED — TREE CHANGED" naming the path and current hash. Do not review
   an unpinned tree.
3. Adjudicate C1–C10 in §6 against the actual files, at path:line level. Run the
   commands in §7 yourself; do not trust this packet's numbers.
4. Adjudicate known issues K-1…K-8 in §8 — confirm, downgrade or reject each, and
   search for deviations not listed.
5. Return the verdict in the exact format of §9.

Permissions — none of these are authorized:
- No writes in the checkout: no edit, format, delete, restore, stage, commit,
  push, install or generated file. Temporary copies/mutations only under the
  system temp directory, deleted before you finish.
- Never open, print or grep the project .env or any .env value; no Keychain,
  mail, ATS, browser profile, résumé, network or live model/Ollama call.
- Do not run the app, an importer, or anything that writes runtime state.
- If a check would need a write or a secret, report it as not verified instead.

A source mutation that proves a guard fails is permitted only on a copy under
the system temp directory (§7.4); never mutate the checkout.
```

---

## 2. What Gate 4 is deciding

Phase 1 is a baseline phase: repair the recorded failures, make the repository installable, create an import-free target package marker, and add the architecture guard that later phases extend. There is **no target behavior yet**, so the review tests conformance of the scaffold and the guards, not the target architecture itself.

The reviewer answers two questions:

1. **Did the implemented scaffold and guard match the approved design and plan, with no unapproved production change?**
2. **Do the phase-1 acceptance claims follow from evidence actually produced in this phase** — or do they borrow evidence from later phases?

A `PASS` certifies the pinned scaffold and records the deferred guards. It does not certify AC01/AC43 behavior that phase 1 does not implement, and it does not authorize the out-of-allowlist repair delta (K-3/R-2).

---

## 3. Pinned tree

Run from `job_automation/`: `shasum -a 256 <path>` (or `sha256sum`).

### 3.1 Code and config under review

| Path | Role | SHA-256 |
|---|---|---|
| `.gitignore` | approved + ignore rules | `23a0ddc056dd183771f9ce1d8b6478a5a09c5d8b6b697d0b3a54d51cf413e638` |
| `pyproject.toml` | approved | `31689fa81955455b652a8054b323cb1703c18e5274c7819448a7cf7a5e19f3fc` |
| `src/job_automation/__init__.py` | approved | `c6600d4b486cee493dff3d4b7a2a3b202dc7bcc0838e3a07baebd3cd2f9f6429` |
| `tests/test_architecture_target.py` | approved | `8b3c96db24e0e45edf7e23727089b0b146d880b65032f23c1dc7fe08db668c41` |
| `tests/test_architecture_boundaries.py` | approved | `f0c859568833a0dca09a71056caf89447217f170d1d3c5190d55536a186056ed` |
| `tests/test_pipeline_misc.py` | approved + repair guards | `bb8ccbda842b8114d6ca458345ae46b9e7946df9bd753e215e40c79cc193cf9b` |
| `tests/conftest.py` | **repair delta** (new) | `fec14b83ed63dfb0cd6fce71abb5125ac7b7621ab4d64950b560fcb25bb33f6b` |
| `tests/test_domain_matching.py` | **repair delta** (modified) | `3bd6b8cba712585631a2497aee833cf8c4b31717c599c7f692c98be0bb79ddb1` |

### 3.2 Authority snapshot

These are the documents the review judges against. If one differs from this table, the reviewer is reading a different plan and must stop.

| Document | SHA-256 |
|---|---|
| `architecture.md` | `8f89ed8cdad1336f6a06391f93f693423876cfe93a440ecee9aa87bf99370958` |
| `plan/readme.md` | `fd2d81bd29830c805aff2b6373c9493aa3a0d3de40c86f591d93737e66edb5cd` |
| `plan/phase-01-baseline.md` | `23b03eaac9bd4dc980af66b3d1555ceb1ed88029a6c427413011b0b76b9ae993` |
| `receipts/phase-01.md` | `bd23348fcd052ae91363556731c9955e196a00f9ac3579a30b676d9fb58f8f6f` |
| `docs/project/acceptance-matrix.md` | `df9061689d0a5a04dae48a16c4ab00de43f1cba6c94e953dd7baa3020e0cec69` |
| `docs/project/decision-register.md` | `850c1a92a46d3e50bb1d7ffd74465c5dc3056d8ebf02ad605a9bc3d3ac3a3ed1` |

`receipts/phase-01.md` and `acceptance-matrix.md` are expected to change at close-out, after the verdict: re-verify these two hashes only at dispatch, then accept close-out edits.

Version control now exists. Branch `main` is at `69ecef56c6812c1612dcaa1ca3a04dce8a6573db` (short `69ecef5`), 235 tracked files, clean worktree, no remote. That commit was created **after** phase 1 was implemented, so it records the delivered tree rather than a pre-phase base: `git diff` still cannot show what phase 1 changed. It does give a clean-tree reference, a staged-path audit and rollback. `.gitignore` gained `.taste-skill/` and `!.env.example` in that commit; no other ignore content changed.

---

## 4. Approved phase-1 outcome (what may exist)

From `phase-01-baseline.md` and `architecture.md` §4.4/§13/§15.2 item 5:

- Baseline green: 8 Python 3.12 annotation `NameError`s repaired, one flaky wall-clock assertion removed (PD-05).
- Installable manifest: `mcp>=2.3.0,<3.0.0`, `job_automation*` in the package include (PD-04). No other dependency change; `pydantic-settings` belongs to phase 4.
- Target scaffold: `src/job_automation/__init__.py` only — docstring + `__version__`, import-free; no behavior, no empty subpackages.
- Architecture guard: `tests/test_architecture_target.py` with empty `LEGACY_TO_TARGET_BRIDGES` and four guards.
- Entry point unchanged: `job-agent = "presentation.web_api:web_main"` (§4.4 item 5).
- `.venv-*/` ignore rule.
- Legacy five-layer packages remain in place and authoritative; no legacy file is modified or removed.

Explicitly **not** phase 1: per-module dependency rules, cycle detection, component direction, IO/framework confinement, bootstrap/composition root, and any `job_automation` production module other than the marker. Those are scheduled later (§6, C7).

---

## 5. Claims to adjudicate

| ID | Claim | Evidence to inspect |
|---|---|---|
| A1 | The target package is a marker only, with no imports or side effects. | `src/job_automation/__init__.py` (7 lines); only file under `src/job_automation/` besides `__pycache__`. |
| A2 | Target → legacy imports are forbidden and enforced by an AST guard. | `tests/test_architecture_target.py:65-72`. |
| A3 | The legacy bridge allowlist is empty, one-way, and requires a removal phase. | `tests/test_architecture_target.py:15,75-79`; architecture §4.4 items 3–4. |
| A4 | The manifest change is exactly PD-04: `mcp` bound plus package include; entry point untouched. | `pyproject.toml:41,53,73-81`; phase plan contract items 3 and 5. |
| A5 | The boundary test lost only the wall-clock bound; all import/config assertions remain. | `tests/test_architecture_boundaries.py:1-42`; PD-05. |
| A6 | The target guards match phase plan contract item 6 and nothing more. | Phase plan lines 39–47; test definitions at 65, 75, 82, 99. |
| A7 | No unapproved production or legacy file changed. | Phase plan "Exact paths"; receipt; §3 hash table; post-hoc-baseline limitation L-1. |
| A8 | The post-review repair is test-only and architecturally inert. | `tests/conftest.py:1-14`; seven `PYTHON_DOTENV_DISABLED` guards; no production import. |
| A9 | Phase-1 AC claims are supported by phase-1 evidence. | Receipt AC table; acceptance matrix rows AC01/AC02/AC03/AC43/AC48; §8 K-3…K-5. |
| A10 | The architecture guard is scheduled to grow, not abandoned. | `phase-02-candidate-skills.md:35,80-82,104`; later phase plans list additions. |

---

## 6. Conformance checklist (verify at path:line)

| ID | Requirement | Where | Expected |
|---|---|---|---|
| C1 | Marker is docstring + `__version__`, no imports. | `src/job_automation/__init__.py:1-7` | `__version__ = "0.1.0"`; no `import`. |
| C2 | No target→legacy imports (`domain`, `application`, `infrastructure`, `persistence`, `presentation`). | `tests/test_architecture_target.py:8,65-72` | AST scan, `violations == []`. |
| C3 | Empty one-way allowlist; each entry names an existing module and a removal phase. | `tests/test_architecture_target.py:15,75-79` | Empty dict; guard fails on a bad entry (§7.4). |
| C4 | Entry point unchanged; target package included; legacy packages still included. | `pyproject.toml:73-81` | `job-agent = "presentation.web_api:web_main"`; `include` contains `job_automation*` and the five legacy patterns. |
| C5 | `mcp` is the only resolution change and satisfies fastmcp. | `pyproject.toml:41,53` | `fastmcp>=4.2.0,<5.0` + `mcp>=2.3.0,<3.0.0`; no `pydantic-settings`. |
| C6 | Boundary test retains AST import rules and web-package confinement; only `< 0.15s` instrumentation removed. | `tests/test_architecture_boundaries.py:1-42` | No `time` import; `FORBIDDEN`, `WEB_PACKAGES`, `violations == []` intact. |
| C7 | Phase 1 does not claim per-module/cycle rules. | Phase plan item 6; `phase-02-candidate-skills.md:35,80-82` | Four guards only; additions scheduled phase 2 and 3/5–8. |
| C8 | No legacy production file changed or deleted. | Phase plan "Exact paths"; receipt | Only listed paths touched; see limitation L-1. |
| C9 | Repair delta touches no production code and no architecture assertion. | `tests/conftest.py`; guard lines | Test-only environment isolation. |
| C10 | Phase-1 paperwork from plan steps 7–8 exists. | `docs/features/architecture-migration/acceptance-receipt.md`; `docs/project/acceptance-matrix.md:3,12` | **Exists** — 49 rows, AC43/AC48 `PENDING`; matrix phase column synced per the receipt. Verify both; do not assume missing (K-6). |

---

## 7. Commands and expected results

Run from `job_automation/`, each separately, recording the real exit code.

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
.venv/bin/python -m pytest -q tests/test_architecture_target.py
.venv/bin/python -m pytest -q tests/test_architecture_boundaries.py
```

Expected on the pinned tree: exit 0 for all five; `392 passed, 4 deselected`; `All checks passed!`; `4 passed`; `6 passed`. The 4 deselections are the pre-existing browser marker, not a gate filter.

Version and packaging facts (`mcp` has no `__version__`; use metadata):

```bash
.venv/bin/python -c "import importlib.metadata as m; print(m.version('mcp'), m.version('fastmcp'), m.version('mcp-job-automation'))"
.venv/bin/python -c "import job_automation, mcp.client.stdio; print(job_automation.__version__)"
```

### 7.4 Guard mutation probe (temp only — proves the guards fail closed)

Copy the minimal tree to a temp directory, inject one violation, and run the target test. Never mutate the checkout. Validated on the pinned tree: each probe yields **1 failed, 3 passed, exit 1**.

```bash
cd job_automation
PY="$PWD/.venv/bin/python"
T=$(mktemp -d)
mkdir -p "$T/tests" "$T/src/job_automation"
cp pyproject.toml "$T/"
cp tests/test_architecture_target.py "$T/tests/"
cp src/job_automation/__init__.py "$T/src/job_automation/"
printf 'import domain\n' > "$T/src/job_automation/bad.py"
(cd "$T" && "$PY" -m pytest -q tests/test_architecture_target.py)
# expected: test_target_package_does_not_import_legacy_modules FAILS
rm -rf "$T"
```

Bridge probe: same temp tree **without** `bad.py`, replace the empty dict with
`{"src/domain/nope.py": "2"}` in the temp copy. Expected: `test_legacy_bridge_allowlist_is_empty`
fails (missing bridge module). A zero-failure mutation means the guard is inert and is a **FAIL**.

Static checks the reviewer should perform directly:

- `grep -n "import\|from" src/job_automation/__init__.py` → none.
- `grep -rn "job_automation" src/domain src/application src/infrastructure src/persistence src/presentation` → no target imports from legacy (allowed only after a bridge with a removal phase; none exists).
- `grep -n "pydantic-settings" pyproject.toml` → no hit.
- `grep -n "submit" src/job_automation -r` → no hit (package is empty).

---

## 8. Known issues and limitations (verify independently)

**K-1 — LOW, document inconsistency.** `architecture.md` §4.4 item 4 says the legacy→target bridge is explicit in `tests/test_architecture_boundaries.py`, but the approved plan and implementation put `LEGACY_TO_TARGET_BRIDGES` in `tests/test_architecture_target.py:15`. The plan is the later approved artifact; the design text is stale. Decide whether this is a docs-only defect (likely) and record the exact correction needed.

**K-2 — LOW, design wording.** `architecture.md` §13 phase 1 mentions "add synthetic fixtures", but `phase-01-baseline.md` lists no fixture deliverable; fixtures are introduced per phase and the phase-1 tests are synthetic. Confirm this is a wording overlap, not an omitted approved deliverable.

**K-3 — EVIDENCE DEPTH, AC43 (premise updated).** An earlier receipt draft recorded `AC43 PASS (baseline preserved)`. The current receipt (§"Acceptance coverage") and `acceptance-receipt.md:75` record **`PENDING`**, so the false `PASS` is already withdrawn; the live question is whether `PENDING` is the right verdict or the case must read `BLOCKED`/`DEFERRED`. `test_single_zero_argument_entry_point` (`tests/test_architecture_boundaries.py:108-112`) asserts only the `[project.scripts]` line. It does not observe a single composition root, constructor injection, absence of a service locator, or resource shutdown, and phase 1 has no `bootstrap.py`. Decide the correct phase-1 verdict and record the exact wording.

**K-4 — MEDIUM EVIDENCE, AC01.** The receipt maps AC01 to `test_declared_stack_matches_manifest` ("no cloud/auth dependency"). The test checks declared dependencies, not "single active Candidate, no signup/cloud backend runtime". The dependency check is legitimate phase-1 evidence for the stack slice, but not for the AC's observable behavior. Judge and record the correct phase-1 verdict.

**K-5 — MEDIUM EVIDENCE, AC03.** The declared-stack guard requires exactly `{fastapi, langgraph, pydantic, langchain-ollama}` and forbids seven cloud/ORM names; it does not check Playwright, JobSpy, MCP, versions, or Electron. The entry-point string is checked separately by `tests/test_architecture_boundaries.py:108-112`; `tests/test_web_entry.py` covers `web_main` argv/port behavior but contains no test named `test_single_zero_argument_entry_point`. Decide whether "verify declared stack against real manifests and entry points" is satisfied for a phase-1 slice or only partially.

**K-6 — PROCESS, phase-1 steps 7–8.** `acceptance-receipt.md` does not exist (PD-08), and `docs/project/acceptance-matrix.md:12` still labels the phase column `Phase (proposed)` with the header note at line 3. Both are required phase-1 outputs and block AC48. Record as a plan deviation; this is not architecture non-conformance of the scaffold.

**K-7 — LOW, vacuous guards by design.** `test_legacy_bridge_allowlist_is_empty` and `test_no_submit_capability_surface` pass with nothing to inspect while the target package is empty. They are extension points, not phase-1 evidence of the rules they will later enforce.

**K-8 — LOW, traceability defect.** `phase-01-baseline.md:99` cites `tests/test_web_entry.py::test_single_zero_argument_entry_point`, but that test exists only in `tests/test_architecture_boundaries.py:108`. `tests/test_web_entry.py` has seven `web_main` tests and no such name. The AC03 evidence row and any receipt copy of it must cite the real path. This is a citation defect, not a missing test.

**L-1 — LIMITATION, post-hoc baseline.** Version control now exists (`main` at `69ecef5`, clean worktree), but that commit was created after phase 1 implemented. It records the delivered tree, not a pre-phase base, so "no legacy production file changed" is still checkable only against the receipt and the §3 pin. A clean `git status` proves nothing about the phase-1 delta; the reviewer must say so rather than infer a clean diff.

**L-2 — LIMITATION, repair delta.** `tests/conftest.py` and `tests/test_domain_matching.py` are outside the phase-1 approved path list; the six `test_pipeline_misc.py` guards are unapproved test edits. Architecturally inert, but an owner amendment or recorded exception is required before phase 2 (same finding as Gate 5 R-2). Gate 4 should not silently normalize it.

**L-3 — Existing test coupling.** `tests/test_architecture_boundaries.py:7` imports `application.orchestrator` at module import, so the boundary test depends on the legacy composition module. This predates phase 1; note it as a migration risk (the test must be re-pointed at the target composition root in phase 8), not a phase-1 defect.

---

## 9. Required verdict format

```text
GATE 4: PASS | FAIL | BLOCKED
Independence: INDEPENDENT — reviewer did not author the phase-1 diff or the repair
Tree: <all code hashes match | mismatched: path=hash,...>
Authority: <all doc hashes match | mismatched: path=hash,...>
Commands: compileall=<exit> pytest=<exit, counts> ruff=<exit> target=<exit, n> boundaries=<exit, n>
Mutation probes: import=<1 failed/3 passed> bridge=<1 failed/3 passed> | not run

Conformance:
- C1 PASS|FAIL — <path:line evidence>
- C2 … C10 (same form)

Findings:
- <SEVERITY> <path:line> — <issue>. Evidence: <observed>. Remediation: <exact>.
  (repeat, or "none")

AC coverage (phase-1 slice):
- AC01 PASS|FAIL|BLOCKED|DEFERRED — <evidence + K-ref>
- AC02 ...
- AC03 ...
- AC43 ...
- AC48 PASS|FAIL|BLOCKED — <gates + paperwork K-6>

Accepted deviations / deferred guards: <list with phase reference>
Not verified: <e.g. legacy-untouched due to L-1; runtime behavior not implemented>
Next permitted action: <one line>
Reviewer/session: <id> <date>
```

`PASS` requires C1–C9 conformant, C10 recorded as the known plan deviation, and no unresolved HIGH finding. K-3 must be resolved explicitly — either the AC43 claim is corrected or the reviewer explains why entry-point evidence satisfies AC43 at phase 1. `BLOCKED` is correct if the tree cannot be pinned, the commands cannot run, or independence cannot be attested. Never return `PASS` while a HIGH finding is open.

---

## 10. Close-out after the verdict

1. Append the verdict verbatim to `receipts/phase-01.md` (Gate scorecard, AC table, handoff receipt).
2. If `PASS`: fix K-3's AC claim wording; obtain the owner amendment for L-2; complete K-6 (acceptance receipt + matrix phase column); then re-pin hashes.
3. Gate 5 (security/privacy) remains independently required — see `plan/phase-01-gate5-handoff.md`. A Gate 4 pass alone does not unblock phase 2.
4. If `FAIL`: apply only the named remediation, re-pin all hashes, and issue a new handoff. Do not reuse this packet's hashes or verdict.
5. Do not start phase 2 until both gates return PASS or the owner records an explicit exception.

## Handoff receipt

`phase-01-baseline | Gate 4 handoff | base_sha 69ecef5 (post-hoc baseline) | 8 pinned code files + 6 authority docs | PD-04, PD-05, PD-08 | AC01, AC02, AC03, AC43, AC48 | this file + receipts/phase-01.md | pending | BLOCKED — NOT INDEPENDENT (inline review) | K-1 stale §4.4 path, K-3 AC43 evidence, K-6 missing paperwork, L-1 no Git, L-2 repair outside allowlist | dispatch an independent architecture reviewer on the §3 hashes; then Gate 5 and the owner amendment`
