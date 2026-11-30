# Amendment 01 — ratify the test-only `.env` isolation guard into phase 1

**Status:** PROPOSED — awaiting owner ratification. **Prepared:** 2026-11-30 against baseline commit `69ecef56c6812c1612dcaa1ca3a04dce8a6573db`.
**Amends:** `phase-01-baseline.md` "Exact paths", "Contracts and changes" (new item 9) and "Rollback".
**Closes:** Gate 4 L-2, Gate 5 R-2. **Does not close:** Gate 4 K-3 (AC43 wording), K-6 / Gate 5 R-3 (paperwork).

This document is a recommendation and a prepared text. It is not an approval: `phase-01-baseline.md` stays unamended until the owner signs §7.

## 1. The problem in one paragraph

Phase 1 was approved with an allowlist (`phase-01-baseline.md` "Exact paths") that does not include `tests/conftest.py`, `tests/test_domain_matching.py`, or seven `monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")` guards inside `tests/test_pipeline_misc.py`. Those edits exist on the tree. They were added after the first Gate 5 pass because the suite was reading the real project `.env`: three reads inside `test_icloud_command_expansion_read_only_env_and_url_security` and one import-time read through `fastmcp` settings, as recorded in `receipts/phase-01.md` ("Post-review security repair") and in the withdrawn S1 claim. The edits are test-only and every gate passes with them, but they are outside the approved change set, so both Gate 4 (L-2) and Gate 5 (R-2) record an open process finding, and `plan/readme.md` §3 invariant 6 requires the coder to stop and escalate exactly this case.

## 2. The delta, precisely

| Path | Change | Extent | Hash | Classification |
|---|---|---|---|---|
| `tests/conftest.py` | new file | 14 lines: module docstring, `os.environ["PYTHON_DOTENV_DISABLED"] = "1"` at line 10, `FASTMCP_ENV_FILE` forced to a nonexistent sentinel at 11–14 | `fec14b83…bb33f6b` | test isolation, collection-time |
| `tests/test_pipeline_misc.py` | 6 guards | `monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")` at 173, 365, 1234, 2169, 2735, 2787 | `bb8ccbda…93cf9b` (also holds the approved `from __future__ import annotations`) | test-local environment isolation |
| `tests/test_domain_matching.py` | 1 guard | same call at 125, before `OllamaLLMClient()` at 193 | `3bd6b8cb…79ddb1` | test-local environment isolation |

No production file is in the delta. `src/` is untouched by it: `git show --stat 69ecef5` lists none of these three files as modified relative to anything, because the baseline commit is post-hoc. The delta contains no new assertion, no removed assertion, no `skip`, no `xfail`, no marker change and no `-k` filter.

## 3. Why ratify instead of revert

1. **Reverting reopens a real exposure, not a theoretical one.** Without `tests/conftest.py`, the suite loads the project `.env` at import time through `fastmcp` settings and inside one iCloud test. That is what the audit-hook probe caught. Gate 5 S1 cannot pass on a reverted tree, so "revert to the approved allowlist" and "pass Gate 5" are mutually exclusive.
2. **The guard makes the suite hermetic, which it was not.** A developer box has a `.env`; CI does not. Without the guard, the suite behaves differently in the two places — the definition of an environment-dependent test. With it, `env -u PYTHON_DOTENV_DISABLED -u FASTMCP_ENV_FILE .venv/bin/python -m pytest -q` still reports `392 passed, 4 deselected`, which is the evidence that no test depends on ambient dotenv state.
3. **It cannot mask a failure in the direction that matters.** Disabling dotenv removes a silent input. A guard that removed an assertion or swallowed an error would be a different thing. The reviewer's check for this is S3: full-suite counts unchanged, no skips added, both approved repairs inspected.
4. **Phase 1's own contract already assumes it.** `phase-01-baseline.md` "Tests and acceptance" requires the repaired suite to pass with only the 4 pre-existing browser deselections. On this machine that is only true with the guard in place; without it the suite reads local secrets. Ratifying the guard makes the approved contract self-consistent.
5. **The alternative is a permanent open process finding.** Leaving it unratified means Gates 4–5 must each record R-2/L-2 as open, `plan/readme.md` §2 keeps phase 2 "APPROVED — ready to execute" while §3 invariant 9 forbids advancing, and every later phase inherits an exception nobody signed.

## 4. Architectural assessment

- **Direction of dependency unchanged.** No `src/` module imports the conftest; it is a pytest collection hook only.
- **No target/legacy boundary touched.** `tests/test_architecture_target.py` and `tests/test_architecture_boundaries.py` assertions are unaffected; the boundary AST scan does not read `tests/`.
- **Scope of blast radius is global but narrow.** `tests/conftest.py` applies to every test in the suite. Any future test that must observe real dotenv parsing has to opt out explicitly by deleting the variable. That is a recorded constraint, not a surprise, and no current test needs it.

## 5. Risk of ratifying

| Risk | Assessment | Mitigation |
|---|---|---|
| Retroactively legitimizes out-of-allowlist edits as a habit | Real. This is the reason the plan has invariant 6. | Single-use amendment, explicitly bounded to these three files and this one repair. Restate that any further out-of-allowlist edit needs its own amendment. |
| A global conftest hides a future test that genuinely needs `.env` | Low. Such a test would fail loudly and add an explicit opt-out. | Record the constraint in the phase file (contract item 9 below). |
| Ratification is read as Gate 5 PASS | Medium. It is not. | The amendment closes the *scope* finding only. S1–S7 and the verdict remain the reviewer's call. |
| `setdefault` vs assignment | Already resolved: `tests/conftest.py:10` assigns unconditionally, which is the R-1 remediation. Ratifying the earlier `setdefault` hash would be wrong, so this amendment pins `fec14b83…`. | Verify the hash before signing. |

## 6. Exact text to apply on ratification

Replace the "Exact paths" list with:

```markdown
Create:

- `src/job_automation/__init__.py`
- `tests/test_architecture_target.py`
- `tests/conftest.py` (amendment 01: test isolation)
- `docs/features/architecture-migration/acceptance-receipt.md`
- `docs/features/architecture-migration/receipts/phase-01.md`

Modify:

- `tests/test_pipeline_misc.py`
- `tests/test_architecture_boundaries.py`
- `tests/test_domain_matching.py` (amendment 01: one dotenv guard)
- `pyproject.toml`
- `.gitignore`
- `docs/project/acceptance-matrix.md` (phase column only; no decision text)
```

Append contract item 9:

```markdown
9. **Test isolation (amendment 01).** `tests/conftest.py` sets
   `os.environ["PYTHON_DOTENV_DISABLED"] = "1"` and points `FASTMCP_ENV_FILE` at a
   nonexistent sentinel before collection, so no test reads the project `.env`.
   Six guarded tests in `tests/test_pipeline_misc.py` and one in
   `tests/test_domain_matching.py` set the same flag locally before constructing
   `OllamaLLMClient`, `ICloudMcpVerificationReader` or `GmailMcpVerificationReader`.
   No assertion is added, removed or relaxed; no production module imports the
   conftest. A future test that must observe real dotenv parsing opts out
   explicitly.
```

Extend "Rollback" to: "delete `tests/conftest.py`; remove the seven dotenv guards; otherwise restore the five modified files and delete the remaining three created paths. Reverting the guards reopens the Gate 5 S1 `.env` finding."

## 7. Ratification block

```text
AMENDMENT 01 — phase-01-baseline test-isolation delta
Tree verified at: ____________________  (expected 69ecef5 / conftest fec14b83)
Decision: RATIFY | REJECT
Owner: ____________________  Date: __________
Notes:
```

**Recommendation: RATIFY.** The guard is the only way the approved phase-1 contract ("suite passes, no extra deselections") holds without reading local secrets. It is test-only, it weakens nothing, and reverting it converts a closed security finding back into an open one. Ratification should be recorded here, mirrored into `receipts/phase-01.md`, and accompanied by no code change.

## 8. What ratification does not settle

- Gate 4 K-3: the AC43 claim still needs corrected wording or an explicit reviewer argument; the entry-point assertion does not observe composition.
- Gate 4 K-6 / Gate 5 R-3: `acceptance-receipt.md` exists but its rows are `PENDING`, and the matrix phase column sync is recorded as done — the reviewer must confirm both rather than trust the receipt.
- Both gates remain `BLOCKED` until an independently dispatched reviewer returns a verdict. This amendment is not a gate.
