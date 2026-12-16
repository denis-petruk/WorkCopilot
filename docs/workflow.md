# Application Workflow

This guide walks through how `job_automation` runs end to end—from launching the terminal app to discovering postings, matching, tailoring 1-page PDFs, filling browser forms, and resolving paused applications.

---

## Launching the App

Everything goes through one entry point: `.venv/bin/python -m job_automation` (`src/job_automation/entrypoints/app.py`).

### Interactive Terminal Menu (Recommended)

Run with no arguments to open the interactive menu:

```bash
.venv/bin/python -m job_automation
```

From that single screen you can:

1. **Load or replace your résumé** — accepts PDF, DOCX, TXT, or Markdown (drag-and-drop paths work directly).
2. **View or edit your profile** — inspect your structured summary, contact details, and country-scoped work authorizations (`profile` and `gaps`).
3. **Run search, tailoring, and forms** — remembers your last job title and location; stop after PDF creation (`--no-form`) or continue into the visible Chrome window.
4. **Run benchmarks** — execute all 7 offline suites (or one suite with `--live` against Ollama) and refresh `benchmarks/README.md` + SVG charts.
5. **Inspect LLM traces** — review recent calls, prompt versions, token counts, latency, and error codes.
6. **Adjust settings or reset the database** — toggle document review or final submission review, or archive `application.db` for a fresh start.

### One-Step CLI Commands

| Goal | Command |
| --- | --- |
| Import a résumé | `.venv/bin/python -m job_automation load /path/to/resume.pdf` |
| Search & tailor PDFs only | `.venv/bin/python -m job_automation run --title "Backend Developer" --location CA --no-form` |
| Filter to one ATS & dry-run before submit | `.venv/bin/python -m job_automation run --title "FullStack Developer" --location "Toronto, ON, CA" --form-site greenhouse --no-submit` |
| Resume an interrupted run | `.venv/bin/python -m job_automation run --resume` (or pass a specific `<RUN_ID>`) |
| Inspect recent LLM traces | `.venv/bin/python -m job_automation traces 25` |
| Run all offline benchmarks & charts | `.venv/bin/python -m job_automation bench all --update-docs` |
| Archive `application.db` & start clean | `.venv/bin/python -m job_automation reset --yes` |

Additional subcommands under the same parser include `profile`, `gaps`, `extract`, `tailor`, `document-review`, `final-review`, and `preferences-*`.

Before starting any form-enabled `run` (or `run --resume`), the CLI checks that `MODEL_FORM` is configured in `.env`; if unset, it exits immediately with code `2` (`config:model_form_unset`) before doing any search or model work. Passing an invalid `--form-site` value exits `2` (`config:form_site_invalid`).

---

## The Compiled LangGraph Run Graph

The entire `run` workflow executes as one durable **LangGraph state graph** (`orchestration/run_graph.py`) backed by a private `SqliteSaver` checkpointer (`run-state.db`).

Why LangGraph here? A real application run has natural human pauses—solving a CAPTCHA, reviewing a tailored PDF, approving a final form submission, or pressing `Ctrl-C` mid-run. Native LangGraph `interrupt` checkpoints let the user stop and run `run --resume` later without repeating job discovery, extraction, or writing calls.

**Important:** Python decides every transition (`orchestration/run_edges.py`). The model never chooses the next node in the run graph.

The diagram below is the exact compiled topology (`build_run_graph().get_graph().draw_mermaid()`, verified automatically in CI by `test_workflow_doc_diagram_is_draw_mermaid_output`):

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	fetch_page(fetch_page)
	score_posting(score_posting)
	rank(rank)
	tailor(tailor)
	doc_review(doc_review)
	form(form)
	form_fill(form_fill)
	captcha(captcha)
	final_review(final_review)
	submit(submit)
	record(record)
	resolve(resolve)
	report(report)
	__end__([<p>__end__</p>]):::last
	__start__ --> fetch_page;
	captcha -.-> form_fill;
	captcha -.-> record;
	doc_review -.-> form_fill;
	doc_review -.-> record;
	fetch_page -.-> report;
	fetch_page -.-> resolve;
	fetch_page -.-> score_posting;
	final_review -.-> form_fill;
	final_review -.-> record;
	final_review -.-> submit;
	form -.-> record;
	form -.-> report;
	form_fill -.-> captcha;
	form_fill -.-> final_review;
	form_fill -.-> record;
	form_fill -.-> resolve;
	form_fill -.-> submit;
	rank --> tailor;
	record -.-> fetch_page;
	record -.-> report;
	record -.-> resolve;
	record -.-> tailor;
	resolve -.-> doc_review;
	resolve -.-> form_fill;
	resolve -.-> report;
	score_posting -.-> fetch_page;
	score_posting -.-> rank;
	score_posting -.-> report;
	submit --> record;
	tailor -.-> doc_review;
	tailor -.-> form;
	tailor -.-> record;
	tailor -.-> report;
	report --> __end__;
	doc_review -.-> doc_review;
	score_posting -.-> score_posting;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

---

## Step-by-Step Walkthrough of a Run

### 1. Preflight & Search (`fetch_page`)
- Confirms an active candidate profile exists (`ready`) and the skill catalog is seeded; otherwise stops immediately with a clear error before touching any job board.
- Requests one bounded page of postings (`results_wanted=10`) through the process-isolated JobSpy adapter, excluding LinkedIn sources and redirects.
- When more eligible postings are needed, the graph can request the next offset page after a backoff delay, up to `jobspy_max_requests` (default `3`). It records whether the run stopped at the quota, the request budget, the end of results, or a search error.

### 2. Pre-Check, Extraction & Matching (`score_posting`)
Every posting on the fetched page is evaluated sequentially before any tailoring starts:

1. **Deduplication & history:** Checks the normalized apply URL (tracking parameters stripped) or employer + requisition ID. Already-applied postings skip (`applied`); duplicates in the batch or unchanged prior skips skip (`duplicate`). Older skips whose extractor, matcher, skill catalog, or profile version changed are automatically re-evaluated.
2. **Optional site filter:** Each posting is tagged with its ATS kind (`greenhouse`, `lever`, `ashby`, `workday`, `smartrecruiters`, `indeed`, `ats`, `external:<host>`, or `unknown`) from its apply URL host (`grnh.se` maps to `greenhouse`, and 8 live ATS domains map to `ats`, which is excluded from `--form-site`). If `--form-site` / `RUN_FORM_SITES` is set, non-matching postings are reported `site_filtered` with zero fetches and are never persisted.
3. **JD fetch & chunking:** Uses the JobSpy description unless it looks missing or truncated (< 600 chars or ends in `"..."` / `"see more"`), in which case Patchright fetches the employer page headlessly. Next, `chunk_jd` splits the posting into labeled sections (excluding ATS metadata footers such as `Job Family Group` and `Time Type`) and computes catalog keyword hits.
4. **Zero-token prescreen:** Drops postings immediately if an unconfirmed security-clearance requirement is present (`hard_clearance`) or if fewer than 60% of the required-section keywords are held (`skills_below_60`).
5. **JD-hash cache & 1-call extraction:** Checks `job_model_cache` by `(jd_sha256, prompt_version)` (0 model calls on a hit). On a miss, `job-model-extract-v8` runs one structured call to extract countries, sponsorship, clearance, minimum years, required/preferred skills, degree, non-skill requirements (with `any_of` alternatives), and unlabeled qualification/duty lines. Every model-returned line is verified verbatim against the source text, deterministic post-processing recalls explicit verbatim JD skills and resets unverified `sponsorship: "not_offered"` to `"unknown"` unless an explicit denial pattern matches, and `with_posting_facts` inherits the posting's country metadata when `countries` is empty.
6. **Deterministic matching (`match_job`):**
   - Evaluates hard gates first: country work authorization (`hard_country`), visa sponsorship mismatch (`hard_visa`, passing `"unknown"`), security clearance (`hard_clearance`), and strict minimum years (`hard_years` with a numbers-only skip detail, using midpoint-length substitutes on year-only résumé spans while keeping month-exact spans unchanged and respecting stated degree-or-years alternatives).
   - Groups required skills so an `any_of` alternative list counts as one requirement met by any held term. Aliases and implied skills in the catalog count as held; `related_to` skills do not.
   - Computes required-group coverage (`met / total`). Below `60%` skips with `skills_below_60`. Degree level (`diploma < bachelor < master < doctorate`) is reported in `match.json` but never causes a hard skip.

### 3. Batch Ranking (`rank`)
All passing postings from the page are ranked deterministically using scheme **W3**:
1. Highest required-group coverage
2. Highest preferred-skill coverage
3. Most met required groups
4. Original batch order (tie-breaker)

The run tailors up to `RUN_MAX_POSTINGS` postings (default `3`, capped at `5`). Lower-ranked postings beyond the cap are reported as `outranked` and are not saved as skipped, so a future run can pick them up straight from the JD cache with zero extraction calls.

### 4. Tailoring & Document Gate (`tailor` → `doc_review`)
For each ranked posting, `TailoringService` builds a compact, relevance-ranked brief of numbered candidate facts (`F1..Fn`) plus the posting's requirements and duties, then calls `tailoring-draft-v4` once to write the résumé summary, fact-cited position bullets, and a 4-paragraph cover letter.

Python then grounds every bullet against its cited fact, drops unsupported claims in the letter, renders structured headers/dates/employers/education/skills from confirmed profile data, and auto-fits both documents into 1-page Letter PDFs (`resume.pdf`, `letter.pdf`) saved alongside `resume.txt`, `letter.txt`, `writer_raw.json`, and `match.json`.

Between tailoring and the browser sits the **Document Gate**:

```mermaid
stateDiagram-v2
    [*] --> Drafted
    Drafted --> Passed: No hard flags
    Drafted --> Revising: Hard flag found
    Revising --> Revised: Re-check clean
    Revising --> Parked: Hard flag persists or revise failed
    Passed --> DocumentReview
    Revised --> DocumentReview
    DocumentReview --> FormOpen: User approves
    Parked --> [*]: Recorded parked (offered in Resolve)
    FormOpen --> [*]
```

- **Hard flags** (`letter_length`, `gap_admission`, `project_attribution`, `date_mismatch`, `unsupported_employer`, `status_mismatch`) trigger at most **one** automatic targeted revision using deterministic Python feedback. If a hard flag survives, the posting parks before any browser opens.
- **Soft flags** (such as `unsupported_tech` or `banned_phrase`) are shown as warnings during user review and never block on their own.
- When document review is enabled (the default), the user inspects both documents and chooses approve, revise (capped at 3 rounds), or cancel. With `--no-form`, the run stops cleanly right after writing the PDFs.

### 5. Browser Auth, Form Filling & Submit Gate (`form` → `form_fill` → `captcha` → `final_review` → `submit`)
When forms are enabled, Patchright opens the employer apply page in a visible Chrome window (`BrowserRunSession` stays open across multi-step logins and CAPTCHA pauses):

```mermaid
flowchart TD
    Page["Live Form or Auth Page"] --> Classify{"Python inspects<br/>visible controls"}
    Classify -->|"All fields resolved"| Prefill["Deterministic Prefill<br/>(0 model calls)"]
    Classify -->|"Auth or non-legal fields remain"| Loop["Bounded FormToolGraph (form-tool-v1)<br/>11 tools · max 8 LLM calls / 12 steps"]
    Loop --> Vault["SecretVault<br/>(opaque cred_N / otp_N handles)"]
    Loop --> Mail["FallbackMailPort<br/>(MCP → IMAP email code)"]
    Loop --> Writer["FormOpenWriter<br/>(redacted résumé prose)"]
    Loop -->|"Secondary MFA, SSO-only, or budget hit"| Park["Fail-Closed Park"]
    Prefill --> Review["Human Final Review<br/>(--no-submit stops here)"]
    Loop --> Review
    Review -->|"Typed 'y' (or review off)"| Gate["SubmissionGate & SubmitLedger<br/>(Python-only, 0 submit tools in loop)"]
```

- **Three-level field handling:**
  - *Level 1 (Legal & hard PII):* Work authorization, sponsorship, EEO, consent, DOB, SSN/SIN, and IDs are handled exclusively in Python from confirmed profile facts (or the form's decline option). Zero LLM calls or overrides.
  - *Level 2 (Non-legal open writing):* Questions like "Why this role?" are drafted by `FormOpenWriter` (`MODEL_WRITER`) from hard-PII-redacted résumé context.
  - *Level 3 (Non-legal screening/logistics):* Questions like start window or "How did you hear about us?" are answered by choosing a valid, non-blocking DOM option validated against the page's exact option list.
- **Authentication & email codes:** Visible controls are classified deterministically (`email_first`, `sign_in`, `register`, `code_entry`, `secondary_mfa`, `sso_only`). Existing OS Keychain credentials are reused first; primary email verification/login codes are fetched via MCP mail (with IMAP fallback) and applied through opaque `otp_N` handles. Secondary 2FA/SMS and SSO-only portals skip fail-closed with zero model or mail calls.
- **Custom widgets:** `react-select` and custom comboboxes are probed during snapshotting to extract valid options, clicked by index, and read back to confirm selection.
- **Cookie and progress checks:** Common cookie banners receive a bounded deterministic dismissal attempt. A bare “Save” button is not treated as a next step. Two unchanged navigation attempts park the form as `form:cookie_blocked` or `form:stuck_no_progress`; the outer page limit remains in place.
- **CAPTCHA pause:** Any CAPTCHA freezes the run (`900 s` timeout) so the user can solve it in the visible browser window.
- **Final review & idempotent submit:** Final submission review defaults to on (`--no-submit` cancels cleanly before reserving a submit). Before any submit click, `SubmitLedger.reserve` records an idempotency key in SQLite so a crash or resume can never double-submit.

### 6. Recording, Parked Resolution & Report (`record` → `resolve` → `report`)
- Every finished posting is appended to `posting_outcomes` as `applied`, `parked`, `failed`, or `skipped` (cancelled and `outranked` postings are not saved). Failed postings retry up to 3 times on `run --resume` before parking as `RETRY_LIMIT`.
- After the ranked loop finishes, the `resolve` step lists parked postings (from this and earlier runs) so the user can supply missing answers, approve parked documents, finish selected postings, or close them (`x<n>`).
- Finally, `report.json` summarizes every posting's outcome, form site, counts, `loop_stop` reason, and tailored file paths. Duplicate occurrences have their own count, parked postings count once by final outcome, and parked rows include a reason and detail. Form trace events contain timestamps and structural counts without field labels, values, or URLs.

---

## Typical Model-Call Budget per Posting

| Pipeline step | Expected LLM calls |
| --- | --- |
| Search, dedupe, site filter, chunking, prescreen, matching, ranking, hard PII, Keychain, submit gate | `0` |
| Job requirements extraction | `0` on JD-hash cache hit; `1` on a new posting |
| Résumé & cover letter tailoring | `0` on draft-digest cache hit; `1` combined draft (+ at most `1` targeted gate revision) |
| Browser form page | `0` when deterministic prefill covers all fields; `1` whole-page call (`form-answers-v3`) or bounded `form-tool-v1` loop (max `8` calls + at most `1` `FormOpenWriter` call) |
| End-of-run gap recommendations | `0` if pool is empty; `1` per run otherwise |

A fresh eligible posting with one simple form page typically uses **~3 local model calls** from start to finish. Measure real usage anytime with `.venv/bin/python -m job_automation traces`.
