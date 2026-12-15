# Known Issues

This page lists **currently open, unresolved issues** discovered during live end-to-end runs and code reviews. Resolved defects are omitted here so you can focus strictly on what still needs attention.

See [project-status.md](./project-status.md) for how these items fit into the fix sequence.

---

## 1. Résumé Intake & Profile CLI

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **P0** | **Conservative prompt token estimator truncates long résumés:** `infrastructure/llm/budget.py` estimates tokens at ~2 chars/token (~2.4x overestimate), shrinking `output_budget` enough that 3–4 page master résumés can hit `done_reason="length"` mid-JSON under default `OLLAMA_NUM_CTX=16384`. | Multi-page résumés fail default `load` unless context/output limits are manually overridden. |
| **P0** | **Planned or study skills promoted into confirmed skills:** Lines explicitly labeled *"planned"*, *"not yet verified"*, or *"current study"* in a résumé PDF are still extracted into confirmed `Candidate.skills`. | Unverified skills can leak into matching and tailored `resume.pdf` files. |
| **P1** | **PDF skill categories lost & wrapped phrases fragmented:** PDF bullet control characters (`\u007f`) leak into category names, several bold skill categories are lost, and wrapped/slashed lines split into broken word fragments. | Inflates the stored skill list and clutters the `Skills: Other:` line on tailored résumés. |
| **P1** | **Project tech stack captures date/URL headers:** `projects[*].tech_stack` sometimes captures the `"YYYY – Present · github.com/..."` header line instead of the explicit `Technologies:` line. | Tailored résumés print dates/links where project technologies belong. |
| **P1** | **Missing credential, role location, and issuer fields:** Extraction can fold degree credentials into `program`, omit explicit city/region lines on roles, or leave certification `issuer` null. | Forces heuristic degree matching and leaves role locations blank on forms and PDFs. |
| **P1** | **Explicit `Status:` caveats dropped:** Prototype or early-stage status disclaimers on roles and projects are dropped during intake. | Tailoring lacks explicit maturity caveats when phrasing bullets. |
| **P1** | **Leadership/community sections omitted:** Dedicated `TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT` sections can be dropped during extraction, and professional-development study lines are mapped inconsistently. | Drops relevant leadership experience for junior/new-grad roles. |
| **P1** | **Header location loses city/region & CLI lacks `region` edit:** Intake can store country-only header location while `gaps` skips `city` and `profile` has no state/province (`region`) prompt. | State/province fields on ATS forms cannot be filled automatically from profile. |
| **P1** | **Error-code masking & missing token counts on failed LLM calls:** `resume_parser.py` overwrites `output_limit_reached` with generic `schema_validation`, `ollama.py` drops non-PII Pydantic field locations, and failed trace rows omit token counts. | Makes debugging intake truncation or schema errors slower than necessary. |
| **P2** | **Verbose extraction schema slows `load`:** Forcing every nullable property into JSON `"required"` and repeating skills across entries inflates output tokens (~6k tokens / ~2 min on 9B models). | Slows fresh résumé ingestion. |
| **P2** | **Direct `load` command prints raw traceback:** `python -m job_automation load` does not wrap `DomainError`/`LLMError` in the clean CLI handler used by other commands. | Displays a stack trace instead of a concise one-line error code. |

---

## 2. Job Search, JD Extraction & Matching

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **P1** | **ATS host map misses `grnh.se` and additional live ATS domains:** `jobs/domain/sites.py` classifies Greenhouse short-links (`grnh.se`) and hosts like `icims.com`, `bamboohr.com`, `dayforcehcm.com`, `workable.com`, `sapsf.eu`, `oraclecloud.com`, and `recruiterbox.com` as generic `external:<host>`. | `--form-site greenhouse` filters out valid `grnh.se` postings. |
| **P1** | **Run stops after one JobSpy page when one posting matches:** With `RUN_MAX_POSTINGS=3`, finding 1 eligible job on page 1 ends the run with `loop_stop=ranked_exhausted` instead of fetching pages 2–3 to fill the quota. | Multi-posting runs under-deliver when page 1 has few matches. |
| **P1** | **Year-only résumé dates collapse to pessimistic experience bounds:** `total_experience_months` uses `.min_months`, collapsing year-only spans (e.g., `2021–2022`, `2024–2025`, `2025–Present`) down to ~1.2 years and skipping most 2+ year roles as `hard_years` with an empty `detail`. | Over-skips qualified candidates with year-only résumé timelines. |
| **P1** | **JD chunking & extraction inaccuracies:** Some `"Required Skills..."` headings misfile metadata footers into `requirements[]`, 9B models occasionally drop explicit JD skills, `countries` can stay empty when location is only in posting metadata, and the single few-shot example biases the model to emit `sponsorship: "not_offered"` even when the JD never mentions visas. | Distorts skill coverage scores, tailoring briefs, and sponsorship checks. |
| **P1** | **Search provider is currently Indeed-only:** Discovery queries Indeed outbound links only rather than searching Greenhouse/Lever/Ashby boards directly. | Reaching specific ATS boards depends on Indeed's outbound links. |
| **P3** | **Duplicate count omitted from summary `counts`:** `report.json` shows total `screened` without a separate `duplicates` counter, making `screened` appear larger than the printed unique posting rows. | Minor reporting confusion in terminal and JSON summaries. |

---

## 3. Tailoring, Document Gate & PDF Rendering

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **P1** | **Résumé renderer fabricates `"Jan"` on year-only dates:** Stored dates like `"2025"` or `"2024"` render as `"Jan 2025"` / `"Jan 2024"` in tailored résumés. | Introduces unstated month precision on output PDFs. |
| **P1** | **Cover-letter word floor parks concise drafts & unconfirmed commute claims can appear:** Clean ~200-word letters fail the `230–320` word hard gate (`DOCS:letter_length`), and the writer can invent hybrid/onsite commute willingness when no work-mode preference exists in the profile. | Forces manual override in `resolve` and requires checking cover-letter location claims. |
| **P1** | **PDF visual formatting defects:** Project titles print literal `**...**` asterisks, wrapped contact lines leave a dangling trailing `·`, Education renders with plain inline dates instead of right-aligned italic dates, and Certifications can be omitted or run together. | Tailored PDFs need manual polish before external submission. |
| **P2** | **Writer brief fact cap drops too many candidate facts:** `_FACTS_CAP` (`3,600` chars) can drop over two-thirds of a detailed profile's facts even inside `num_ctx=16384`, forcing older roles into single-bullet verbatim fallbacks. | Reduces tailoring depth on multi-role profiles. |
| **P2** | **General tailoring polish backlog:** Cover-letter openings, cross-document consistency, and one-page fill-density balancing remain open for follow-up tuning after the core brief and layout fixes land. | Occasional short half-page résumés or generic letter openings. |

---

## 4. Browser Forms, Traces & Reporting

| Severity | Issue | Current Impact |
| --- | --- | --- |
| **P1** | **Cookie banners & bare `"Save"` button loop on external ATS pages:** Blocking cookie-consent overlays leave `0` visible form fields while `_NEXT` matches `"Save"` across all `MAX_PAGES=15` iterations without a stuck-page progress guard. | External portals with cookie banners spin until page-limit park instead of dismissing or failing fast. |
| **P1** | **Blank form trace rows & missing form park reasons in `report.json`:** `_form_trace` omits `ts`/`workflow`/`trace_meta` (printing blank rows in `traces`), and form-parked postings write `reason: None, detail: ""` into `report.json`. | Hides why a form parked during debugging. |
| **P2** | **Double-counted `parked` metric:** A single posting that parks at the document gate, gets resolved, and later parks during form fill is counted twice in `counts.parked`. | Overstates parked count in run summaries. |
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
