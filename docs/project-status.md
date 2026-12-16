# Project Status

> **Last updated:** 2026-12-16
> **Offline health** — `1,737` tests passed locally. All seven offline benchmark suites passed, and Ruff and strict mypy reported no errors.
> **Live end-to-end health:** Safety controls, intake budget/CLI ergonomics, ATS classification, JD verification, and years-matching midpoint are verified live; remaining intake truthfulness/compact extraction, search paging, tailoring/PDF layout, and external-ATS form navigation fixes are merged offline and awaiting live end-to-end verification.

---

## Current Snapshot: What Works vs. What Does Not Work

| Area | Offline Suite | Live End-to-End Status |
| --- | --- | --- |
| **Privacy, Safety & Preflight** | Passing (`0` secret leaks, `0` legal overrides) | **Working (verified live)** — JSONL traces emit zero secrets/PII, `MODEL_FORM` preflight stops misconfigured runs before search, `--no-submit` executes zero clicks, and browser failures exit cleanly into `report.json`. |
| **1 · Résumé Intake (`load`)** | Passing (`16-extraction` 1.0 + intake suite) | **Partially broken live** — Token estimation (`3.5` chars/token), trace error codes/tokens, code-only `load` errors, and `city`/`region` editing work live. Truthfulness/PDF parsing fixes are merged offline and awaiting live verification. **Does not work reliably live:** single-call `resume-extraction-v12` on `qwen3.5:9b` hits the `8,192` completion-token cap on `100%` of attempt-1 runs (`339–410s` with retry; `0/5` clean in control, max `3/5` clean with experimental single-call mitigations). A 4-call section-split prototype (`F2`) ran `20%` faster than `v11` (`138.3s`, `4,890` tokens, `0` cap hits) but had a deterministic role/project over-splitting bug and remains unmerged. |
| **2 · Search & Matching (`run`)** | Passing (`02-match` 0.8132, `11-pipeline` 1.0, `16-extraction` 1.0) | **Core working live; paging unverified live; Indeed-only** — `grnh.se` (`greenhouse`) and 8 ATS hosts (`ats`), year-only midpoint (`matcher-v3`), and `job-model-extract-v8` work live. Multi-page continuation and `counts.duplicates` are merged on `main` but not yet verified live. **Not built yet:** direct Greenhouse/Lever/Ashby board search (discovery depends on Indeed outbound links). |
| **3 · Tailoring & PDF Output** | Passing (`03-tailor` 1.0, `tailoring-draft-v5`) | **Merged on `main`, not yet verified live** — Year-only date preservation, `_FACTS_CAP = 9,000` writer brief, `170–320` word cover-letter gate with commute-claim blocking, and PDF layout fixes pass offline tests. Live end-to-end check and one-page fill-density / opening polish remain open. |
| **4 · Browser Forms & Reports** | Passing (`04-forms` 1.0, `07-run` 1.0) | **Merged on `main`, not yet verified live** — Cookie banner dismissal, bare `"Save"` exclusion, two-step stuck-form guard, and deduplicated parked-form reporting pass offline tests. **Not verified / not built:** live external-ATS run, live mid-form browser crash-and-resume, and automated `BlockerPolicy` (mandatory video interview, payment, identity verification). |

---

## What Currently Does Not Work / Needs Decision Before Next Live Run

1. **Live résumé extraction cap overflow (`P0`):** `resume-extraction-v12` consistently overflows `8,192` tokens on attempt 1 with `qwen3.5:9b` (see the 45-trial matrix in [history.md](./history.md)). Experimental toggles were excluded from `main`. Decide between: (a) approving a `<= 4`-call section-split intake budget and fixing the deterministic over-splitting bug in `F2`, or (b) slimming the `v12` schema/prompt to fit under `8,192` tokens in one call.
2. **Unverified merged fixes on live sites:** Intake truthfulness parsing, multi-page search + duplicate counts, tailoring/PDF layout fixes, and external-ATS cookie/stuck-form guards are all green offline (`1,737` tests, `7/7` benchmarks) on `main`, but have not yet passed a live end-to-end run.
3. **Not yet implemented:** Direct ATS board search beyond Indeed (`P1`), live crash-and-resume verification (`P2`), tailoring opening/density polish (`P2`), and automated `BlockerPolicy` for video/payment/ID-check postings.

---

## Why We Fix Upstream First

Live testing showed that errors cascade down the pipeline: a noisy or inaccurate résumé profile corrupts matching, tailoring, and form filling downstream, while site-filter and years-matching issues starve live form testing of real postings.

```mermaid
flowchart LR
    I["1. Intake Parsing & Budget"] --> M["2. Search, JD Extract & Matching"]
    M --> T["3. Tailoring Brief & PDF Layout"]
    T --> F["4. Browser Forms & Reports"]
```

---

## Immediate Roadmap

All open items are tracked in [known-issues.md](./known-issues.md):

1. **Fix live résumé extraction reliability (`P0`):** Resolve the attempt-1 `8,192`-token cap overflow on `qwen3.5:9b` (either fix section-split `F2` over-splitting under an approved `<= 4`-call budget, or slim `v12` for single-call headroom).
2. **Run combined live verification on `main`:** Verify the merged offline fixes (intake truthfulness, multi-page search + duplicate counts, tailoring/PDF layout, and `--no-submit` Greenhouse/external-ATS form runs including cookie banners, stuck-form guard, and MCP/IMAP email verification).
3. **Follow-up features:** Direct ATS board search beyond Indeed, live mid-form crash-and-resume test, tailoring density polish, and automated `BlockerPolicy`.

---

## Future Architectural Directions

These options are **not scheduled yet** and require explicit design review before implementation. All of them preserve existing safety invariants (fail-closed `SubmissionGate`, human CAPTCHA pause, local-only privacy boundaries, and LinkedIn exclusion).

### OS-Level GUI Automation ("Computer Use") as an Alternative Browser Driver

Current form automation uses Patchright over Chrome DevTools Protocol (CDP). While DOM inspection is fast and reliable for structured ATS forms (`react-select` comboboxes, validation messages, file inputs), strict anti-bot layers (such as aggressive Cloudflare configurations) can still detect CDP instrumentation and synthetic browser events at the protocol level.

Because browser control already sits behind hexagonal port boundaries (`FormPort`), an OS-level driver driving a standard, uninstrumented Chrome window is a viable future direction:

1. **Path A — Local OCR + OS Input (lightweight, zero extra LLM calls):** Capture the active browser window, locate visible labels and buttons using macOS native Apple Vision OCR, and dispatch real OS-level pointer/keyboard events (`Quartz` / `CGEvent`).
2. **Path B — Accessibility Tree + OCR Fallback:** Inspect structured browser UI elements through the macOS Accessibility API where exposed, falling back to Apple Vision OCR for custom controls.
3. **Path C — Hybrid Driver Routing:** Keep Patchright/DOM as the primary driver for standard ATS portals (Greenhouse, Lever, Ashby) and switch to the OS-level driver only on strict anti-bot portals or when CDP encounters a protocol block.
4. **Path D — Isolated Virtual Display / VM Execution:** Run OS-level input inside a secondary virtual display or lightweight VM so cursor and keyboard automation does not interfere with the user's active desktop session.

**Trade-offs to weigh before adopting:**
- **Focus contention:** OS-level input hijacks the desktop cursor and keyboard unless isolated (Path D).
- **Form fragility:** Complex multi-step ATS forms (dynamic validation errors, scrollable comboboxes, hidden fields) are harder and slower to drive reliably from pixels/OCR than from DOM structure.
- **Behavioral limits still apply:** Eliminating CDP detection does not bypass rate limits, session-pattern checks, or account-level anti-automation policies (LinkedIn remains excluded regardless of driver).
