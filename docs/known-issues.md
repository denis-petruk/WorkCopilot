# Known Issues

This page lists **currently open, unresolved issues** discovered during live end-to-end runs and code reviews. Resolved defects are omitted here so you can focus strictly on what still needs attention.

See [project-status.md](./project-status.md) for how these items fit into the fix sequence.

---

## 1. Résumé Intake & Profile CLI

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **Fixed (verified live)** | **Conservative prompt token estimator truncated long résumés:** now uses `3.5` chars/token plus one token per message. | Verified live on a 4-page master CV under default `16384`/`8192` settings. |
| **Fixed (pending live check)** | **Planned or study skills promoted into confirmed skills:** lines labeled *"planned"*, *"not yet verified"*, or *"current study"* are excluded from confirmed `Candidate.skills` in code. | Offline tests pass; live master-CV check pending. |
| **Fixed (pending live check)** | **PDF skill categories lost & wrapped phrases fragmented:** control characters (`\u007f`) are stripped, bold categories preserved, and wrapped phrases normalized in code. | Offline tests pass; live master-CV check pending. |
| **Fixed (pending live check)** | **Project tech stack captures date/URL headers:** `Technologies:` lines are extracted cleanly instead of date/repo headers. | Offline tests pass; live master-CV check pending. |
| **Fixed (pending live check)** | **Missing credential, role location, and issuer fields:** education credentials, role locations, and certification issuers are parsed and retained in code. | Offline tests pass; live master-CV check pending. |
| **Fixed (pending live check)** | **Explicit `Status:` caveats dropped:** prototype or early-stage status disclaimers on roles and projects are preserved in code. | Offline tests pass; live master-CV check pending. |
| **Fixed (pending live check)** | **Leadership/community sections omitted:** dedicated `TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT` sections and study lines are handled deterministically in code. | Offline tests pass; live master-CV check pending. |
| **Fixed (verified live)** | **Header location and region:** `profile` asks for region (state/province), and `gaps` lists both city and region as non-blocking. | Verified live; profile fills state/province for ATS forms. |
| **Fixed (verified live)** | **Error codes and token counts on failed LLM calls:** specific failure codes are kept, failed trace rows carry token counts when Ollama reports them, and schema failures record field names and error types without values. | Verified live; intake failures are diagnosable directly from `traces`. |
| **Open (P0 — live)** | **Single-call `resume-extraction-v12` hits the `8,192`-token cap on `qwen3.5:9b`:** In a 45-trial live A/B matrix (`N = 5`/variant), `v12` control and every single-call toggle (`reasoning_off`, `deterministic`, `retry_feedback`, `gap_detail_guard`, and combined `F1`) hit the `8,192` completion-token cap on `100%` of attempt-1 runs (`339–410s` wall time with retry; max `3/5` clean). A 4-call section-split prototype (`F2`) achieved `0` cap hits, `0` leaks, `4,890` tokens, and `138.3s` wall time across `5/5` runs, but had a deterministic over-splitting bug (`6` roles / `4` projects vs `3` / `3`) and exceeds the single-call intake budget. | **Not working reliably live on long résumés.** Experimental toggles were excluded from `main`. Next step: either approve a `<= 4`-call section-split budget and fix the deterministic over-splitting bug, or slim `v12` to fit well under `8,192` tokens in one call. See [history.md](./history.md). |
| **Fixed (verified live)** | **Direct `load` command printed a raw traceback:** `load` prints the error code only and exits with status 1. | Verified live; failures show one line instead of a stack trace. |

---

## 2. Job Search, JD Extraction & Matching

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **Fixed (pending live check)** | **Search paging:** A run can request additional pages until the quota or request budget is reached. | Offline cases cover sparse pages and stop reasons; live verification remains. |
| **P1** | **Search provider is currently Indeed-only:** Discovery queries Indeed outbound links only rather than searching Greenhouse/Lever/Ashby boards directly. | Reaching specific ATS boards depends on Indeed's outbound links. |
| **Fixed (pending live check)** | **Duplicate count:** `report.json` counts duplicate occurrences separately from unique posting rows. | Offline report reconciliation passes; live verification remains. |

---

## 3. Tailoring, Document Gate & PDF Rendering

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **Fixed in code, live check pending** | **Résumé renderer fabricated `"Jan"` on year-only dates:** Stored dates like `"2025"` or `"2024"` rendered as `"Jan 2025"` / `"Jan 2024"` in tailored résumés. | Introduced unstated month precision on output PDFs. Year-only dates now print as written. |
| **Fixed in code, live check pending** | **Cover-letter word floor parked concise drafts & unconfirmed commute claims could appear:** Clean ~200-word letters failed the old `230–320` word gate, and the writer could invent hybrid/onsite commute willingness. | Letters of 170–320 words now pass. Hybrid or onsite claims are blocked unless the posting or profile confirms them, and revision requests state the exact word delta. |
| **Fixed in code, live check pending** | **PDF visual formatting defects:** Project titles printed literal `**...**` asterisks, wrapped contact lines left a dangling trailing `·`, Education used plain inline dates, and Certifications could be omitted or run together. | Fixed: duplicate skill names appear once, Education has right-aligned italic dates, and Certifications print. |
| **Fixed in code, live check pending** | **Writer brief dropped too many candidate facts:** The brief limit (`3,600` chars) could drop over two-thirds of a detailed profile's facts, forcing older roles into single-bullet fallbacks. | The limit is now 9,000 characters, with at least two facts kept per role. |
| **P2** | **General tailoring polish backlog:** Cover-letter openings, cross-document consistency, and one-page fill-density balancing remain open for follow-up tuning after the core brief and layout fixes land. | Occasional short half-page résumés or generic letter openings. |

---

## 4. Browser Forms, Traces & Reporting

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **Fixed (pending live check)** | **Cookie banners and stalled forms:** Common banners receive a bounded dismissal attempt, bare `"Save"` is not a next action, and two unchanged steps park with a reason. | Offline cases pass; external sites still need live verification. |
| **Fixed (pending live check)** | **Form traces and reporting:** Events include timestamps and structural detail; parked forms retain a reason and detail and final parked postings count once. | Offline trace privacy and report checks pass; live verification remains. |
| **P2** | **Live resume after mid-form browser crash unverified:** Account credentials save before the register click so resume should not re-register, but full live crash-and-resume verification is still pending. | Covered by offline tests only until live verification completes. |

---

## 5. Internal Code Hygiene & Deferred Features

### Minor Code Cleanups
- **`TracePublisher._emit` (`shared/llm_trace.py`)** catches `BaseException`/`Exception` too broadly in a way that can swallow `asyncio.CancelledError`, and best-effort trace handlers drop events without incrementing a dropped-event counter.
- **`SubmissionGate`**: Turning final review off and back on immediately revokes automatic authorization at dispatch, but an existing per-posting grant could survive the toggle.
- **`_HARD` regex (`forms/domain/fill.py`)**: Contains duplicate/redundant alternatives that can be simplified.
- **Duplicate run-setup binding (`entrypoints/_job_search.py` & `app.py`)**: Interactive runs bind `ports.form` before wrapping interrupts, leaving an unused initial binding.
- **Narrowing type ignores (`orchestration/run_graph.py`)**: Several `# type: ignore` comments lack explicit reason codes and can be replaced with narrower types.
- **`app_state.json` writes**: Currently overwrite in place (`O_TRUNC`) instead of atomic temp-file + `os.replace` (affecting only remembered last search title/location on an interrupted write).

### Deferred Feature: Automated Blocker Policy
Automated detection and handling of postings requiring **mandatory video interviews** (`SKIP_JOB`), **payment** (`SKIP_JOB`), or **identity verification** (`ASK_USER` / park) is planned for a future release. Until implemented, handle those cases manually using [runbook.md](./runbook.md).
