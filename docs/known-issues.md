# Known Issues

This page lists **currently open, unresolved issues** discovered during live end-to-end runs and code reviews. Resolved defects are omitted here so you can focus strictly on what still needs attention.

See [project-status.md](./project-status.md) for how these items fit into the fix sequence.

---

## 1. Résumé Intake & Profile CLI

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **Fixed (pending live check)** | **Conservative prompt token estimator truncated long résumés:** the estimator used ~2 chars/token (~2.4x overestimate), which could cut 3–4 page master résumés off mid-JSON under the default context size. It now uses 3.5 chars/token plus one token per message. | Default `load` keeps the full output budget for 16k-character résumés. Confirm on a real master CV. |
| **Fixed (pending live check)** | **Planned or study skills promoted into confirmed skills:** Lines explicitly labeled *"planned"*, *"not yet verified"*, or *"current study"* in a résumé PDF are still extracted into confirmed `Candidate.skills`. | Unverified skills can leak into matching and tailored `resume.pdf` files. |
| **Fixed (pending live check)** | **PDF skill categories lost & wrapped phrases fragmented:** PDF bullet control characters (`\u007f`) leak into category names, several bold skill categories are lost, and wrapped/slashed lines split into broken word fragments. | Inflates the stored skill list and clutters the `Skills: Other:` line on tailored résumés. |
| **Fixed (pending live check)** | **Project tech stack captures date/URL headers:** `projects[*].tech_stack` sometimes captures the `"YYYY – Present · github.com/..."` header line instead of the explicit `Technologies:` line. | Tailored résumés print dates/links where project technologies belong. |
| **Fixed (pending live check)** | **Missing credential, role location, and issuer fields:** Extraction can fold degree credentials into `program`, omit explicit city/region lines on roles, or leave certification `issuer` null. | Forces heuristic degree matching and leaves role locations blank on forms and PDFs. |
| **Fixed (pending live check)** | **Explicit `Status:` caveats dropped:** Prototype or early-stage status disclaimers on roles and projects are dropped during intake. | Tailoring lacks explicit maturity caveats when phrasing bullets. |
| **Fixed (pending live check)** | **Leadership/community sections omitted:** Dedicated `TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT` sections can be dropped during extraction, and professional-development study lines are mapped inconsistently. | Drops relevant leadership experience for junior/new-grad roles. |
| **Fixed (pending live check)** | **Header location and region:** `profile` now asks for region (state/province), and `gaps` lists both city and region as non-blocking. | Profile fills state/province for ATS forms. |
| **Fixed (pending live check)** | **Error codes and token counts on failed LLM calls:** specific failure codes are kept, failed trace rows carry token counts when Ollama reports them, and schema failures record field names and error types without values. | Intake failures are easier to diagnose from `traces`. |
| **P2** | **Verbose extraction schema slows `load`:** Forcing every nullable property into JSON `"required"` and repeating skills across entries inflates output tokens (~6k tokens / ~2 min on 9B models). | Slows fresh résumé ingestion. |
| **Fixed** | **Direct `load` command printed a raw traceback:** `load` now prints the error code only and exits with status 1. | Failures show one line instead of a stack trace. |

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
