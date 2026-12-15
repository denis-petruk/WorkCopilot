# Terminal Application Workflow

Current implemented state (updated 2026-12-15; open defects and Run-3 cascade analysis are in [project-status.md](./project-status.md) and [known-issues.md](./known-issues.md)). The application (`job_automation/`) serves one user with one candidate profile on Python 3.13 (`.venv`). One posting executes at a time and one local Ollama model call executes at a time (`SerializedLLMPort`). **Deterministic Python owns the core pipeline, gates (`SubmissionGate`, `hard_pii`, Keychain, CAPTCHA pause, `secondary_mfa`/`sso_only` skips), and control flow; bounded `FormToolGraph` tool calling handles multi-step site auth and unresolved non-legal form fields (2026-12-14 owner amendment).** Quality gates are described in [testing-benchmarks.md](./testing-benchmarks.md). Matching and tailoring policy is in the last section of this file.

## Entry Points & Interactive Terminal App

Primary entry point: `.venv/bin/python -m job_automation` (`src/job_automation/__main__.py` -> `src/job_automation/entrypoints/app.py`).

### Interactive Terminal App (No Arguments)
Launches a single-screen menu covering the full workflow:
1. **Load / replace résumé** — PDF, DOCX, TXT, or MD (drag-and-drop paths supported; local PII scrubbing before LLM extraction; immediately ready to run).
2. **View / quick-edit profile** — human-readable summary, contact details, and country-scoped work authorizations (`profile` / `gaps`).
3. **Run job search & tailoring** — remembers last title and location; runs bounded discovery -> extraction -> deterministic match -> 1-page PDF résumé & cover letter, with optional continuation into the windowed Patchright form stage (the form is reached since Stage 35, while Search stays Indeed-only: R2-F18 partly fixed; custom comboboxes are probed for their options and selected by clicking the option, R2-F15; see [known-issues.md](./known-issues.md)).
4. **Run benchmarks** — all 7 offline suites or one stage (`--live` with Ollama on explicit owner command); updates `benchmarks/README.md`.
5. **Inspect LLM traces** — displays recent metadata-only JSONL trace events (model, `prompt_id`/`prompt_version`, tokens, latency, errors).
6. **Settings & DB reset** — toggles document review / final submission review, or archives `application.db` for a clean start.

### Direct One-Step CLI
- `.venv/bin/python -m job_automation load <resume_path>` — ingest résumé and prepare candidate profile.
- `.venv/bin/python -m job_automation run [--title ...] [--location ...] [--no-form] [--resume [RUN_ID]]` — run the bounded pipeline, tailoring up to `RUN_MAX_POSTINGS` ranked postings (default 3; values above 5 are capped at 5) one at a time (`--no-form` stops after PDF generation; `--resume` continues an unfinished run from its checkpoint; `--no-submit` stops before the final submit, with no reserve and no click; `--form-site <kind>` is repeatable and overrides `RUN_FORM_SITES`, which restricts tailoring to the listed form sites such as `greenhouse`). Each screened posting shows its form site (`greenhouse`, `lever`, `ashby`, `workday`, `smartrecruiters`, `indeed`, `external:<host>` or `unknown`) in the terminal and in `report.json`; postings outside the filter are reported `site_filtered` and never fetched. The run report carries `loop_stop` (`cap_reached`, `ranked_exhausted`, `requests_exhausted` or `stopped`) and per-outcome `counts`. An invalid site value exits 2 with `config:form_site_invalid` before any search. A forms-on run (`run` or `run --resume`) with `MODEL_FORM` unset exits 2 with `config:model_form_unset` before any search or model call. All commands live in one argparse tree in `entrypoints/app.py`; benchmarks run as `python -m job_automation bench ...`.
- Other subcommands of the single app: `profile`, `gaps`, `extract`, `tailor`, `document-review`, `final-review`, `preferences-*`. There is no standalone resolve subcommand.
- `.venv/bin/python -m job_automation traces [N]` — inspect the last `N` LLM trace events (default 25).
- `.venv/bin/python -m job_automation bench <stage|all> [--update-docs] [--live] [--compare A B]` — run offline/live benchmarks and refresh `benchmarks/README.md`.
- `.venv/bin/python -m job_automation reset --yes` — archive `application.db` and start fresh.

## Implemented Pipeline Stages & Benchmarks

All core workflow stages are implemented and backed by 1,564 offline tests and 7 offline benchmark suites under `benchmarks/` (typed runners in `src/job_automation/benchmarks/`):

| Stage | Implemented Capability | Benchmark Suite |
|---|---|---|
| **1 · Intake & Profile** | Local PII scrubbing, single-call structured extraction (`resume-extraction-v11`), `v1->v2->v3` migration, SQLite WAL + CAS storage, field-by-field `profile`/`gaps` prompts | `16-extraction` (résumé & JD skill recall) |
| **2 · Search, Extraction & Matching** | Process-isolated JobSpy offset paging, `OD-25` / A08 deduplication, deterministic JD chunker, single-call verbatim-evidence extraction (`job-model-extract-v7`: code-filled qualification lines, duties, non-skill items with `any_of`, generic-name rejection, company/summary chunking), deterministic match & skip routing | `02-match`, `16-extraction` |
| **3 · Grounded Tailoring & PDFs** | Confirmed-evidence selection, 1 combined writer call for résumé + cover letter, Python-rendered headers/dates/employers, deterministic 1-page Times Letter PDFs (`reportlab`) | `03-tailor` |
| **4 · Forms, Accounts & Submit Gate** | Windowed Patchright ATS filling (visible-only snapshot), Keychain-backed site credentials, MCP/IMAP verification codes (`FallbackMailPort`), bounded `FormToolGraph` (`form-tool-v1`) + `FormOpenWriter` (`form-open-writer-v1`), CAPTCHA pause, mandatory fail-closed human final review | `04-forms` |
| **5 · Issue Resolution & Recommendations** | Re-routing parked postings after clarifying work authorization or missing facts, plus gap-ranked project/certification recommendations | `05-resolve` |
| **6 · End-to-End Bounded Pipeline & Tracing** | Bounded `run` pipeline (`JobSpy -> JD -> match -> PDF -> optional form`), owner-only JSONL LLM tracing (`trace_sink.py`), and single-file terminal app (`entrypoints/app.py`) | `07-run`, `11-pipeline` |

The delivery queue and pending hardening tickets are tracked in the project backlog, outside this document.

**Stage 31 (implemented, owner decision 2026-12-12, A12-R24 / A25):** the whole `run` is one LangGraph state graph (see Run Transitions) with `interrupt` for CAPTCHA, document review, final submit and resolve, and resume through a `SqliteSaver` checkpointer in the private `~/.local/share/job-automation/run-state.db`. Python decides every route; outside the Auth+Form tool loop the model never chooses control flow. Intake stays outside the graph. `langgraph` is imported only by `orchestration/run_graph.py`, `orchestration/form_graph.py`, and `entrypoints/bootstrap.py`. **Interrupts:** the run pauses with `interrupt` at CAPTCHA (`captcha`, 900 s deadline, then parked `CAPTCHA_TIMEOUT`), document review (`doc_review`: approve, revise once per decision, cancel; cap 3 then parked `REVIEW_LIMIT`) and final review (`final_review`: submit, changes, cancel; cap 3 then parked `REVIEW_LIMIT`). Only `submit` clicks, and only after `SubmitLedger.reserve` succeeds, so a replayed resume never clicks twice. Interrupt payloads carry keys, codes and sanitized labels only; owner answers are never in resume values. Ctrl-C at an interrupt reports `stopped=paused`. **Outcomes and resume:** the graph checkpoints to `run-state.db` (`SqliteSaver`, `thread_id=run_id`) and `run --resume` continues it with 0 search, extraction and writer calls. Outcomes are `applied`, `parked`, `failed`, `skipped` (cancelled and outranked are not persisted); a parked posting is offered by the `resolve` step of the same `run` (this and earlier runs), where the owner selects postings to finish or close. Stages 22–36b are implemented; Live Owner Run 3 verified preflight, zero-secret traces, clean form exit, and `site=<kind>` display while uncovering `R3-F1`–`R3-F23` across intake, matching, tailoring/PDF, and external-ATS cookie/navigation handling (see [project-status.md](./project-status.md) and [known-issues.md](./known-issues.md)). Live Greenhouse (`S35-05`) and login/MCP-mail (`S36-06`) checks await Run 4 after Stages 37–41 land.

## Verification, Tracing & Owner Handoff

- **Offline verification**: every change passes `compileall`, `pytest -q`, `ruff check src tests`, `mypy --no-incremental src tests`, `.venv/bin/python -m job_automation bench all --update-docs` (7/7 PASS) and an independent architecture and security review of the diff (see [testing-benchmarks.md](./testing-benchmarks.md)).
- **Owner-only JSONL tracing (`src/job_automation/infrastructure/tracing/trace_sink.py`)**: `TracingLLMPort` writes metadata-only JSONL records to `<app_data_root>/traces/YYYY-MM-DD.jsonl` (mode `0600`, controlled by `JOB_AGENT_TRACE=true|false`) containing timestamps, workflow/node, model tag, `prompt_id`/`prompt_version`, token counts, latency, and error codes — never raw PII or secrets.
- **Owner handoff**: each ticket specifies one `operator_check` command inside `J:` (`python -m job_automation ...`). Real-data checks stay pending until executed locally by the owner.

## Run Transitions

`python -m job_automation run` handles one bounded batch, scores every posting on the batch page, ranks the postings that pass by required group coverage, then preferred coverage, then more met required groups (ties kept in batch order; W3, see the Ranking rule), tailors the ranked postings in order until `run_max_postings` (default 3, 1..5) have been tailored (a posting that parks or is cancelled lets the next ranked one run), and continues each into the form stage up to the final submit review (the form is reached since Stage 35, while Search stays Indeed-only: R2-F18 partly fixed; see [known-issues.md](./known-issues.md)); `--no-form` stops after the tailored files. Failed postings are recorded `failed` and retried on `run --resume` (cap 3, then parked `RETRY_LIMIT`); a resumed run keeps its original title and location. Python decides every step; the model is called once per posting for extraction and once for tailoring; forms use deterministic prefill first, and the bounded `form-tool-v1` loop (<= 8 model calls / 12 tool steps) only for auth controls and non-legal unresolved fields (decisions.md §17).

**Compiled run graph (`orchestration/run_graph.py`, D29):** the diagram below is the `get_graph().draw_mermaid()` output of the compiled graph (`build_run_graph`, checked by `test_workflow_doc_diagram_is_draw_mermaid_output`). Conditional edges are dotted; routing is decided by `orchestration/run_edges.py`, not by the model.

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

The detailed decision diagram for the same run follows.

```mermaid
flowchart TD
    Start[Explicit run command] --> Preflight{Active candidate + skill catalog?}
    Preflight -->|no| Err[stopped=error: no_candidate / empty_skill_catalog]
    Preflight -->|yes| Batch[JobSpy batch: results_wanted=10]
    Batch --> Next{Unhandled posting in batch?}
    Next -->|no| Any{Any posting in batch passed match?}
    Any -->|yes| Rank[Rank by coverage; ties keep batch order]
    Rank -->|rank 2 and below| Out[Report outranked; not saved as seen or skipped]
    Rank -->|rank 1| Tailor
    Any -->|no, request cap left| Page[Next batch at offset+10 after backoff]
    Page --> Next
    Any -->|no, cap reached or no results| Report
    Next -->|yes| Pre{Pre-check}
    Pre -->|duplicate or applied| Skip[Record skip reason]
    Pre --> JD{JobSpy description complete?}
    JD -->|yes| Chunk
    JD -->|missing or truncated| Page2[Headless page on job_url_direct]
    Page2 -->|jd_unreachable, jd_blocked, jd_not_found| Skip
    Page2 --> Chunk[Deterministic chunker: five fixed keys]
    Chunk --> Prescreen{Python prescreen: clearance cue or skills below 60 percent}
    Prescreen -->|hard_clearance or skills_below_60| Skip
    Prescreen --> Cache{JD-hash cache hit?}
    Cache -->|hit| Match
    Cache -->|miss| Extract[One slim extraction call: v7 job model]
    Extract -->|extraction_invalid| Skip
    Extract --> Match{Python match}
    Match -->|hard fail or skills_below_60| Skip
    Match -->|proceed| Scored[Keep coverage score for ranking]
    Scored --> Next
    Tailor[One tailoring call: résumé + letter]
    Tailor --> Files[Write resume and letter as txt and PDF, mode 0600]
    Files -->|--no-form| Report[report.json; stopped=after_tailoring]
    Files --> Form[Tailor review, filled browser page, final review]
    Form -->|typed yes only| Submit[Submit behind fail-closed gate]
    Form -->|cancel or EOF| Report2[report.json; not recorded]
    Submit --> Report3[report.json; stopped=after_form]
    Skip --> Next
```

The document gate (`A10-R30`) sits between tailoring and the form stage. A hard-flagged draft gets at most one targeted revision (`revise` with Python feedback; 0 extra calls on a digest-cache hit), and a hard flag that survives, or a failed revise call, parks the posting with `form_status=parked` and `DOCS:<flag>` reasons, so no browser opens. The posting is recorded `parked` in `posting_outcomes` (documents and `writer_raw.json` kept) and is offered by the `resolve` step of the same run, where the owner may approve the documents and continue to the form.

```mermaid
stateDiagram-v2
  [*] --> drafted
  drafted --> passed: no hard flag
  drafted --> revising: hard flag
  revising --> revised: re-check clean
  revising --> parked: hard flag left
  revising --> parked: revise call failed
  passed --> document_review
  revised --> document_review
  document_review --> form_opened: owner approves (flags shown, never blocking)
  parked --> [*]: before form; recorded parked, offered by resolve
  form_opened --> [*]
```

0. **Preflight**: no active candidate with intake `ready` (`run:no_candidate`) or an empty skill catalog (`run:empty_skill_catalog`) stops the run with `stopped=error` before any JobSpy request; nothing is recorded and the next step names the intake commands.
1. One JobSpy request with `results_wanted=10`. Every posting of the batch page is scored before any tailoring. A further request (`offset + 10`, after `jobspy_backoff_seconds`) happens only when no posting of the batch passes the match, up to `jobspy_max_requests` per run.
2. Pre-check before any browser or model work: a fingerprint seen in this batch or in `pipeline_postings` skips `duplicate`; a terminal APPLIED identity or a recorded `applied` outcome skips `applied` (A08 / `OD-25` keys); a legacy `tailored` row reads as `parked`, not `applied`, and is offered by `resolve`; a skip caused by extraction, prescreen or matching is re-evaluated when the extractor, matcher, skill-catalog or profile version has changed, and otherwise stays `duplicate` with the original reason shown in the report.
3. JD source: the JobSpy description unless it is empty, shorter than 600 characters, or ends in an ellipsis or "see more"; otherwise a fresh headless page on `job_url_direct`. Navigation error or HTTP >= 400 skips `jd_unreachable`; a challenge, password field, login URL, or LinkedIn final URL skips `jd_blocked` (never solved), as does a description withheld by the JobSpy sanitizer (identifier or oversize) or a located block failing the same sanitizer; no tagged block with at least two section headings skips `jd_not_found`.
4. Chunker: keys `about_company, responsibilities, requirements, skills, keywords`; `keywords` are skill-catalog hits over the full JD; an absent section is an empty string. A dropped section (benefits, about, ...) ends at the next mapped heading or at a short unmapped `X:` heading, after which lines route like lines under no heading.
5. Prescreen (0 tokens, before any model call): an explicit security-clearance or citizenship cue with no confirmed owner fact skips `hard_clearance`; best-case owned share of a headed required section below 60% skips `skills_below_60` (headingless or empty required passes; preferred skills ignored). Cache: `job_model_cache` keyed by JD SHA-256 + prompt version; a hit skips the model call (`calls=0`). Extraction (v7): exactly one call with all chunks and per-chunk keyword hints plus one one-shot example; the model returns no title, company, about_company or requirements. Code fills `requirements` with the qualification lines of headed chunks and the verified unlabeled lines the model returns; `duties` come from Responsibilities lines (capped at 20 lines and 2000 characters, whole lines only, overflow traced). Non-skill items (degree, experience, portfolio, and similar) carry their `any_of` alternatives, each verified as a substring of its source line. Generic names (for example "Software Development") are rejected from required and preferred skills, and domain phrases ("... industry") become domain requirements. Company Description text goes to `about_company`; Job Summary text is discarded. Model-returned lines are verified verbatim before storage, and an unverified line is dropped and counted. The validity gate counts model-derived content only, with at most two calls per JD. Invalid schema, context overflow, or a model with no skills, non-skill items, verified model lines, or minimum years skips `extraction_invalid` (no repair); `detail` is the code (`schema`, `context_overflow`, `empty`); any other model error (down, timeout, unsupported) stops the run with `stopped=error`, leaves the posting unrecorded, and saves the raw answer as `extract_raw.txt`. Ollama HTTP errors keep the server's short sanitized detail (one line, at most 160 characters), for example `local Ollama returned error status 400: invalid model name`.
6. Python match (see below) for every posting of the batch; postings that proceed are ranked by required group coverage, then preferred coverage, then more met required groups (ties keep batch order). The ranked postings get one tailoring call each (document gate revision at most once per flagged draft) up to `run_max_postings` tailored postings; the rest are reported as `outranked` and are not saved, so the next run re-ranks them from the JD-hash cache (0 extraction calls on a hit). Résumé and cover letter render as one-page Letter PDFs before anything is written. The résumé is auto-fit to one page deterministically (0 model calls): it shrinks gently to 9pt, then trims the lowest-ranked bullets in tier order (bullet, then project, then position), with a fresh shrink pass after each tier; a PDF that is still too long stops the run (`run:pdf_failed:too_long`). A PDF that is empty or outside cp1252 stops the run (`run:pdf_failed:<kind>`).
7. Per-posting artifacts in `output/<run_id>/<posting>/` (`jd.json`, `chunks.json`, `job.json`, `match.json`, `resume.txt`, `letter.txt`, `resume.pdf`, `letter.pdf`; all mode `0600`; `resume.pdf` may omit bullets trimmed by the 1-page auto-fit that remain in `resume.txt`) and `report.json` with last step reached, skip reasons per posting, and one next step. `report.json` has one entry per job key: a later duplicate sighting never replaces an earlier row, a later real outcome does, and a precheck-parked row keeps its original park reason and detail.
8. The run stops after `run_max_postings` postings are tailored (`after_form` once the form stage ran, `after_tailoring` with `--no-form`) or when no postings are left; a final `resolve` step then offers parked postings (this and earlier runs). After tailoring, the form stage reviews the tailored pair, opens the page in a visible browser with the PDFs, and requires typed `y` at final review to submit; `c` cancels the posting (not recorded) and the run moves to the next ranked one; EOF cancels and stops the run. `report.json` carries `form_status` (`applied`, `parked`, `cancelled`, `not_run`), `form_reasons`, and written `documents`. An infrastructure failure (search unavailable, Ollama down, browser launch, mail network) stops the run with `stopped=error`; skips and outcomes decided so far are kept, the posting in progress is recorded `failed`, and `run --resume` re-runs it. A browser error on the form stage, before submit, records the posting `failed` with a code-only reason (`form:browser:<code>`), keeps earlier outcomes in `report.json`, and stops the run; the browser message is never kept, because it can contain typed values. `run --resume` re-runs that posting without registering the site account again. Passwords are redacted from browser errors before they reach logs, traces or the terminal. Issue resolution runs inside this run (the `resolve` step).
9. The legacy hidden `run --apply` path was removed (2026-12-12). `run` with injected ports is refused with exit 2 (`run:offline_unsupported`); the 07-run benchmark drives `run_pipeline` directly with offline fakes.
10. `load <path>` / `extract --resume-file` ingests a résumé and asks the owner to confirm the extracted profile; `--yes` skips only profile confirmation and never confirms upfront facts (they remain for `profile` / `gaps`).

## Search, Extraction & Matching

- Only an explicit run command starts discovery. LinkedIn is excluded as both source and application destination, redirects included. Candidate location, remote-work, and seniority preferences remain fixed.
- Paging is by offset only. Title expansion was removed as dead code (2026-12-12). Discovery uses `results_wanted=10` per request, next offset only after the batch is exhausted, up to `jobspy_max_requests` (default 3) per run with `jobspy_backoff_seconds` between requests.
- Deduplicate with A08 / `OD-25` keys (employer application URL without tracking parameters, or employer plus requisition ID). Permanent history is `posting_outcomes` (migration 0006, append-only: `applied`, `parked`, `failed`, `skipped`), written alongside `pipeline_postings` (first outcome wins) and terminal APPLIED identities. A posting is recorded when its outcome is reached; a `failed` posting is retried on resume and parked `RETRY_LIMIT` after three retries.
- Skip reasons: `duplicate`, `applied`, `jd_unreachable`, `jd_blocked`, `jd_not_found`, `extraction_invalid`, `hard_country`, `hard_visa`, `hard_clearance`, `hard_years`, `skills_below_60`, `outranked` (passed the match but ranked below the `run_max_postings` cap; report only, never saved).
- Match rule: missing work authorization for a posting country is `hard_visa` when sponsorship is not offered, else `hard_country`; an authorized candidate who requires sponsorship in a country not offering it is `hard_visa`; a required clearance is `hard_clearance`. Years are checked before coverage: the overall minimum (`min_years`) is strict (`total_months >= 12 * min_years`, no tolerance) and is `hard_years` when short, unless the posting offers a degree or experience alternative stating the same number of years and the candidate meets its degree side (`met_by_alternative`). Undated positions fail closed (`hard_years`); with no candidate background wired, years are `unknown` and nothing is skipped. Requirements are groups: an `any_of` group is one requirement met by any held term, and a held term short on its own minimum years gives `hard_years` unless another term in that group is fully met. Required-group coverage below 60% is `skills_below_60`. The degree ladder is diploma < bachelor < master < doctorate (bare "degree" means bachelor); a degree is never a skip. Any hard fail or low coverage skips; otherwise proceed. A posting with no required groups proceeds. No parking, no close-match route on the bounded `run` path.
- Work authorization and sponsorship come strictly from confirmed country-scoped candidate facts.

## Tailoring, Settings & Accounts

- Generate a factual one-page résumé and cover letter together in one call using selected evidence. Omit missing details. Deterministic grounding in Python (0 model calls, flags kept): `ground_bullets` grounds résumé bullets to profile facts by fact id, dropping bullets that cite an unknown fact or add unsupported terms, and an emptied position falls back to its top fact; `drop_unsupported` removes cover-letter sentences carrying an unsupported number, tech term, or credential-status claim. Document gate (`A10-R30`, `TailoringService.gated`, run in the tailor step of `run_pipeline` before any browser opens): **hard flags** are `letter_length`, `gap_admission`, `project_attribution`, `date_mismatch`, `unsupported_employer` and `status_mismatch`. **Soft flags** (for example `letter_resume_mismatch`, `unsupported_tech`, `banned_phrase`) never block. A posting with a hard flag gets one targeted revision (the letter if it has a hard flag, otherwise the résumé; never a second call; at most one automatic revision per digest). Feedback is built from Python `GATE_TEMPLATES`, not model text. If a hard flag survives the revision, or the revision call fails, the posting is `parked` before the form with `form_reasons` `DOCS:<flag>`: no browser opens, nothing is recorded as applied, and the documents plus `writer_raw.json` (the unmodified draft, the revision and `bullet_drops`, mode 0600) are still written. Owner approval at document review is unchanged: flags are listed with short hints before the approve prompt, and approval is never blocked by flags. Invented facts are evaluated in the benchmark (`03-tailor`).
- Three controls: **document review** (initially on), **final submission review** (initially on), and a **reserved CAPTCHA toggle** (disabled, no assigned action). Document review freezes the run; approval advances to filling; requested changes revise only the flagged document and return to review.
- Persist final-review settings. Turning review off explicitly authorizes automatic submission, explains the consequence in the terminal, and announces it at each search start while off. Turning review on revokes automatic authorization immediately. When review is on, freeze at the completed form; changes return to filling and re-review; "Yes, submit" authorizes one click on this posting. Check authorization in Python at the execution boundary (fail-closed), persist the attempt before dispatch, count only confirmed applications, and never blind-retry a click.
- Upload the approved résumé at the first supported opportunity. Store employer site, candidate email, and Keychain reference in SQLite; store generated strong passwords only in the OS Keychain (`KeyringStore` in `infrastructure/secrets/credentials.py`, behind the `CredentialStore` Protocol in `forms/application/account.py`). Reuse site logins; retry a transient site error before employer password recovery; replace stored password after reset.
- Connect the candidate's mailbox via `FallbackMailPort(McpMailAdapter, ImapMail)` (`MCP_MAIL_ENABLED` stdio `shell=False` or HTTP primary, falling back to Gmail/iCloud IMAP on `None`/transport failure while propagating `MailNotAuthorized`); limit access to the current site's verification, login-code, or recovery message using Python-only `extract()` (email bodies never reach LLM prompts; OTPs live behind ephemeral `SecretVault` handles and are purged immediately after `apply_email_verification_code`). Sign-in secondary MFA (`secondary_mfa`) and SSO-only auth (`sso_only`) skip fail-closed for the run with `0` LLM or mail calls.
- Launch application Chromium in a visible window so the live page can be handed to the user. CAPTCHA pauses the entire run for manual verification; resume only on confirmed site success; unclear stays paused. Never automate CAPTCHA solving.

## Form Pages & Saved Answers

Stage 35: `Job.apply_page` opens the employer apply URL, resolved by the shared `employer_apply_url` helper. The form site label and the opened page therefore come from the same URL (D18). Only a direct Greenhouse host is `greenhouse`; an employer page that embeds a Greenhouse board (`gh_jid`) is `external:<host>` (D12).

1. After upload and page changes, inspect the actual fields. Python fills confirmed facts and scoped defaults, corrects conflicting autofill, and verifies retained values. Candidate notice period defaults to 0 days until overridden in profile.
2. Map choices deterministically first. Use "Other" with the confirmed answer when offered. Group remaining eligible fields into one resolver call per page that needs it (sending only field handlers, allowed choices, and relevant facts). Validate choices before filling; preserve truthfulness.
3. Work authorization, consents, and legal declarations require explicit applicable facts or choices. Hard PII (SSN/SIN, DOB, government ID, criminal/credit/drug/clearance) never enters model context or traces (0 calls); fill deterministically from confirmed scoped facts or ask the human privately. A hard_pii field without a confirmed fact is parked through the private sensitive-field route, and its value is never sent to the model, even as evidence. Leave optional unresolved fields blank.
4. If the resolver finds no truthful choice for a required field, skip for the run and list **every** required ERROR on the page with its label and explanation (takes precedence over missing facts and removes the posting from issue resolution). Otherwise collect **all** missing required facts visible on the page before parking. Custom comboboxes (for example react-select) are probed during the snapshot: the adapter opens the widget, waits a bounded time for the listbox, reads the option texts, and sends Escape, with no value change. A combobox with options is answered as a select and chosen by clicking the matching option, then the shown value is verified (one retry at most). A combobox with no options, or more than 500, is filled by type-and-pick. If no option matches or the choice does not show, the field fails closed with a value-free `option_not_found` or `option_not_selected` error (R2-F15; see [known-issues.md](./known-issues.md)).
5. Answers immediately update the candidate profile within their scope (employer-specific tied to employer; country-specific tied to country) without another save prompt.

Stage 36 (scoped hybrid form & auth tool-calling amendment, `2026-12-14`):
1. `ChromePage._SNAPSHOT` excludes invisible non-file inputs while preserving `input[type="file"]` with its `visible` flag (`R2-F9` fixed); visible auth controls are typed (`AuthControl`) and classified deterministically into `email_first`, `sign_in`, `register`, `code_entry`, `secondary_mfa`, or `sso_only`. Hidden auth password fills fail closed (`PageError("hidden_input", ...)` with `0` hidden fills).
2. `BrowserRunSession` stays open across multi-step auth (`email_first -> sign_in -> code_entry -> form`) and human `captcha` pauses (`entrypoints/_job_search.py:_drive`), closing only in `_drive`'s `finally`.
3. `FormService.fill` runs deterministic `_prefill_page` first (`0` model calls when all fields resolve); when auth controls or `is_non_legal_model_target` fields remain, `LangGraphFormToolLoop` (`orchestration/form_graph.py`, `StateGraph` + `ToolNode`, `form-tool-v1`, no checkpointer, `max_llm_calls=8`, `max_tool_steps=12`, `max_empty_repeats=3`) drives `FormToolbox` at `ollama_temperature` (`0.0`) with `<untrusted_dom>` framing, routing open-ended prose through `draft_open_response` -> `FormOpenWriter` (`form-open-writer-v1`, `MODEL_WRITER`, `writer_temperature`, `redact_hard_pii`).
4. `run_graph.py` (`form_fill`) passes hard-PII-redacted résumé context to `FormService.fill` and parks fail-closed on terminal skips (`MFA`, `SSO_ONLY`, `AUTH_FAILED`) or budget exhaustion (`budget_exhausted`). Zero submit or CAPTCHA-solver tools exist on `FormToolbox` or `LangGraphFormToolLoop`.

Auth + Form tool-calling boundary (`form-tool-v1`): 11 allowlisted tools, caps 8 LLM calls / 12 tool steps / 3 empty repeats. Credentials and codes are opaque handles (`cred_N`, `otp_N`) resolved only in Python; mail comes through `FallbackMailPort`. Fields resolve in 3 levels (see [security.md](./security.md) §1): Level 1 legal + hard PII = Python/confirmed profile only, never the model; Level 2 non-legal open writing = `FormOpenWriter`; Level 3 non-legal closed/screening = a valid non-blocking DOM option. `SubmissionGate` exposes 0 submit tools.

```mermaid
flowchart TD
    Page[Form or auth page] --> Classify{Python classifies controls}
    Classify -->|all fields resolve| Prefill[Deterministic prefill, 0 model calls]
    Classify -->|auth or non-legal fields left| Loop[FormToolGraph form-tool-v1: 11 tools, caps 8/12/3]
    Loop --> Vault[SecretVault: cred_N / otp_N handles]
    Loop --> Mail[FallbackMailPort: MCP then IMAP]
    Loop --> Writer[FormOpenWriter: non-legal prose]
    Loop -->|MFA, SSO, budget| Park[Fail-closed park]
    Prefill --> Review[Human final review]
    Loop --> Review
    Review --> Gate[SubmissionGate: 0 submit tools in loop]
```

## Issue Resolution & Report

**Status: wired into `run`.** The run graph's `resolve` node (after the ranked loop, and on `run --resume`) uses `ResolveService` through its split methods (`pending`, `questions`, `close`); the 05-resolve benchmark exercises the same service. Parked postings are listed with `resumable` set, and a posting whose recorded documents changed fails closed. Resuming after a browser error re-runs the failed posting without registering the site account again (covered by offline tests; a live check is still pending).

Show parked postings with employer and reason; the user selects which to finish (unselected skipped for this run only). Batch outstanding questions for selected postings, consolidating equivalent questions within scope, and include close-match country questions for profile enrichment. Resume selected postings sequentially at saved steps using updated facts and original match scores.

If the site discarded the form, reopen and refill with the same approved documents and confirmed facts, reusing matching answers. Ask newly revealed missing required questions immediately during resolution, finishing or skipping the current posting before starting the next.

Report confirmed applications and skipped postings with reasons. Across **applied jobs and close matches**, prioritize shared gaps and link each recommendation to the jobs it helps (up to 3 projects and 3 certifications total, fewer when evidence is thin).

## Model-Call Estimates

| Task | Expected calls |
|---|---|
| Identity, filtering, scoring, routing, account access, review, submission, hard PII | 0 |
| Title expansion | removed (dead code, 2026-12-12) |
| Job requirements extraction | Run path: exactly 1 batched call per posting, no repair; invalid output skips `extraction_invalid` |
| Tailoring | 1 combined draft, 1 targeted revision per requested change |
| Form page | 0 if deterministic; 1 batched call (`form-answers-v3`) or bounded `FormToolGraph` (`max_llm_calls=8` at `temp=0.0` + `<=1` `FormOpenWriter` call at `writer_temperature`) |
| Recommendations | Target 1 per qualifying end-of-run pool; 0 for an empty pool |

Measure actual calls (including retries and revisions) via `benchmarks/` and `trace_sink.py` (`python -m job_automation traces`). A fresh eligible posting with one form page costs ~3 model calls before revisions or run-level recommendations.

---

## Matching & Tailoring Policy

The terminal workflow above defines eligibility, weights, cutoffs, evidence selection, review and targeted revision. The pure qualification resolver provides skill and experience facts. Benchmarks: `02-match`, `03-tailor`, `11-pipeline`, `16-extraction` ([testing](./testing-benchmarks.md)).

### Current behavior (as of 2026-12-12, delivery stage 22)

**Extraction** (`job-model-extract-v7`, `infrastructure/llm/job_inference.py`): one model call per new JD (0 on a `job_model_cache` hit). The model fills countries, sponsorship, clearance, `min_years`, `required_skills`, `preferred_skills`, `degree`, and the qualification, duty and preferred lines of the unlabeled text plus `non_skill_requirements`. Title and company come from posting facts. `requirements` holds the qualification lines verbatim (code-filled from headed chunks, verified for unlabeled lines), and `duties` holds the Responsibilities lines (capped). Duty lines never enter `requirements` and never keep a skill required, and a skill named only in duty or preferred lines moves to preferred. `model_requirements` takes a skill's evidence quote from `requirements` first and then from `duties`, so a duty-only skill quotes its duty line. Non-skill items carry `any_of` alternatives (for example a degree or experience alternative). Generic names are rejected and domain phrases become `domain` requirements. A deterministic prescreen (`jobs/application/pipeline.py:prescreen`) skips a posting before any model call on an unrelieved clearance cue or when under 60% of the JobSpy keywords in the required section are owned. Ownership is resolved through the skill catalog (aliases and implied skills count; `related_to` never does), and posting keywords are normalised before lookup (stage 26).

**Matching** (`match_job` in `jobs/domain/policies.py`, stage 28): the first hard failure skips (country authorization, visa sponsorship `not_offered` vs `requires_sponsorship`, security clearance, then years). Requirements are professional groups from `requirement_groups` (the same builder `model_requirements` uses): a group is one requirement, an `any_of` group is met by any held term, and a held term short on its own `minimum_years` gives `hard_years` unless another term in that group is fully met. Coverage = met required groups / required groups; the 60% floor skips with `skills_below_60` (`coverage` is 0.0 on a country, visa, clearance or years skip). Overall `min_years` is strict (`total_months >= 12 * min_years`, no junior tolerance). Candidate years are the merged union of all positions of the active candidate, current role up to today, at the lower bound; undated positions only give `missing` and `hard_years`; no background wired gives `unknown` with no skip. An alternative that states the same years as `min_years` (for example "degree or 2 years of experience") is `met_by_alternative` when the degree side is met (`met` or `met_expected`); an unverifiable alternative such as "a portfolio" gives `unknown` with no skip. The degree ladder is diploma < bachelor < master < doctorate; the requirement is the lowest level named, and a bare "degree" is bachelor. Degree statuses are `met`, `met_expected` (an expected credential), `met_by_alternative`, `missing`, `unknown` or `not_required`; a degree is never a skip. Every result fills `matched`, `missing`, `years` and `degree` (including on skips); `match.json` carries exactly these keys for years and degree. A label never appears in both `matched` and `missing`. Skill ownership resolves through the skill catalog (`skills`, `skill_relations`): an alias or an implied skill counts as owned, while a `related_to` skill stays missing (for example owning `Azure SQL` does not cover `SQL Server`). The same closure feeds evidence selection for tailoring (stage 26).

**Ranking** (`rank` with `RANK_SCHEME` = W3 in `jobs/domain/policies.py`, stage 28): each JobSpy page is scored in full and ordered by required group coverage, then preferred coverage, then more met required groups, then batch order (ties keep batch order). The run stops after the first tailored posting, and the rest are reported `outranked` (not recorded). Scheme comparison and rationale: `docs/features/stage-28-match-groups/design.md#decisions`.

**Tailoring** (`tailoring-draft-v4`, `tailoring/`): one writer call per posting (0 on an unchanged draft digest).
- Evidence: positions, skills, positions (max 4, 4 highlights each), skills (24, floor 6), projects (max 2, first 3 highlights), certifications (max 3, word overlap > 0) and coursework (max 6) are ranked by literal word overlap with the requirement terms and quotes.
- Brief: the model sees a posting brief built from the `PostingAsks` carried on `Job.asks` (requirement lines, duties, non-skill asks, years and degree), work mode and location, must-haves and nice-to-haves. Offer lines (benefits, salary, pay, pension, EEO and similar cues) are filtered out by `is_offer_line`. Lines are placed in this order: head, work mode and location, years and degree, must-haves, requirement lines, duties, non-skill asks, nice-to-haves; trimming removes whole lines from the end of that order, never inside a line. Facts `F1..Fn` are scored by `fact_score` (2 × catalog-term hits + content-word hits against requirement lines and duties) and the lowest-scored are cut first (ties cut from the list end). Pins survive the cut: the master summary, the best-scored coursework and the best-scored certification. `facts_dropped` counts the cut facts. Caps: posting brief 2,200 chars, facts 3,600 chars, total guarded input 8,000 chars; system prompt pinned <= 2,400 chars; 3,200 arithmetic ceiling; `max_tokens` 2,200 at `context_limit` 8,192, so the output budget stays 2,200 tokens. Arithmetic: estimated tokens are (len+1)//2+1 per message and prompt_est + 256 + 2,200 <= 8,192, so prompt <= 5,736 tokens, about 11,468 chars; system <= 3,200 (pinned at 2,400) + user <= 8,200 gives a worst case of 5,958 tokens and an output budget of 2,200. The writer prompt is a LangChain `ChatPromptTemplate` (system rules plus one human template with the tagged blocks).
- Grounding: the allowed set is the full confirmed profile, not only the selected evidence. A bullet may use an alias, parent or child of a tool in its cited fact (catalog kin from `skill_kin`; `related_to` never counts), but no other tool or number. Dropped bullets are counted as `bullets_dropped` on the writer trace row, which also carries `prompt_version`. Each résumé bullet must cite a fact of its own position and add no tool (except catalog kin of a tool in that fact) or number absent from that fact (checked via grounding terms), else it is dropped (`bullet_dropped`); a position left empty falls back to its top fact. Letter sentences carrying an unsupported number, tech term or a finished-status claim for an expected credential are dropped. Soft flags never trigger a call, repair, route change or upload block; hard flags are handled only by the document gate above.
- Rendering (`RESUME_RENDERER_VERSION` `resume-render-v3`, stage 26; v2 added in stage 25): Python renders contacts (`City, Region` or `City, Country` locations), employers, titles (with `(Co-op)` or `(Internship)` once when the stored employment type says so), project titles with the stored stack line after `·` when present (stage 26), dates, skills (grouped by stored category, then by name, `Other` last), projects, certifications (`Name — Issuer, Date: description`), education and a separate `## Languages` section after education; the model writes only the summary, bullets and letter. Co-op and internship status highlights are never rendered as bullets. A renderer version change invalidates cached drafts.

### Contract (approved `A10`, amended by `A10-R30`)

A factual résumé and letter generated together, with targeted revisions. A hard flag gets one targeted revision and, if it survives, parks the posting before the form; soft flags never block. Owner approval at document review is unchanged. One-page résumé. Cover letter: 230–320 words, exactly 4 short paragraphs (`check()` flags `letter_shape` when the count is not 4), direct first-person voice, no admission of missing experience. Excluded phrases: "passionate", "leverage", "synergy", "I am confident that", "grounded in", "drive impact", "cutting-edge", "fast-paced environment", "I am writing to apply".

Legacy `ResumeQualityReport` / `MetricBand` thresholds are historical baselines requiring design validation.

### Known gaps

The run-1 audit lists 48 findings against this behavior (F13/F14/F15/F16/F19/F22/F35, writer no longer sees duties and list-order fact cut, are addressed by stage 29; flat matching, permanent skips, rendering defects) and the fix tickets 24–31.
