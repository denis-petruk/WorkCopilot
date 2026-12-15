# Known issues

Backlog taken from the end-to-end audits of the local pipeline. Each row is a one-line paraphrase. Status values: `open`, `partly fixed`, `fixed`; a row is `fixed` only with audit or later-ticket evidence, otherwise it stays `open`. Target is the planned ticket number (24-41) or `later` with a reason. `R2-*` rows come from the second run audit; `CR1-*` rows come from a code review of the form, run and trace code (2026-12-14); `R3-*` rows come from Live Owner Run 3 (2026-12-15 — full cascade analysis, evidence, and 5 solutions per defect in [project-status.md](./project-status.md)).

| id | severity | finding | status | target |
|---|---|---|---|---|
| F1 | P0 | Extraction v6 dropped the verbatim requirement lines | fixed | 27 (`job-model-extract-v7`: code-filled qualification lines) |
| F2 | P0 | Responsibilities are never extracted or modelled | fixed | 27 (`duties` on `JobModel`) |
| F3 | P1 | Generic phrases are extracted as required skills | fixed | 27 (generic-name rejection; domain phrases become non-skill requirements) |
| F4 | P1 | Preferred items and duties are promoted to required | fixed | 27 (duty-only and preferred-block skills move to preferred) |
| F5 | P1 | Alternatives inside a qualification are lost | fixed | 27 (`non_skill_requirements` with `any_of`) |
| F6 | P2 | Chunking misfiles sections | fixed | 27 (company description to `about_company`; job summary discarded) |
| F7 | P1 | Prescreen skips postings before the model runs, without aliases or an audit trail | fixed | 26 (aliases and implied skills count in prescreen and match; stage 26) |
| F8 | P1 | Matching uses a flat skill list and ignores any-of groups | fixed | 28 (any-of groups count once; required group coverage) |
| F9 | P1 | Required years and degree are never checked | fixed | 28 (overall `min_years` and degree statuses in `match.json`; alternatives honoured) |
| F10 | P1 | The skill alias catalog is nearly empty | fixed | 26 (seed expanded and upgraded in place; stage 26) |
| F11 | P2 | The unchecked outcome is noise instead of explicit matched and missing lists | fixed | 28 (`matched` and `missing` lists on every result; `unchecked` removed) |
| F12 | P2 | Ranking is too coarse | fixed | 28 (rank by W3: required groups, then preferred, then met required groups, then batch order) |
| F13 | P0 | The writer no longer sees the job description | open | 29 |
| F14 | P0 | The most relevant candidate facts are cut before the writer sees them | open | 29 |
| F15 | P1 | Evidence relevance is literal word overlap against a few requirement lines | open | 29 |
| F16 | P1 | Administrative and experience requirements are removed before tailoring | open | later (not covered by the audit recommendations) |
| F17 | P1 | The candidate profile has no commute, relocation or in-person preference facts | open | later: decision D15 (stage 26) puts these in the `JobPreferences` aggregate, asked through the A11 question batch, not inferred from the CV; implementation moved to F38 (needs F16) |
| F18 | P0 | No quality gate between tailoring and the form | resolved by stage 30 | 30 |
| F19 | P1 | Writer bullets are discarded by the grounding check | open | 29 |
| F20 | P1 | Project-to-employer attribution is not checked | open | 30 |
| F21 | P1 | Gap admission in the letter is not detected | open | 30 |
| F22 | P2 | Grounding checks against the trimmed selection, not the confirmed profile | open | 29 |
| F23 | P2 | Letter length is enforced only as a flag | open | 30 |
| F24 | P1 | Skill groups in the résumé are scrambled | open | 26 (in code; awaiting the operator check) |
| F25 | P1 | The stored skill list contains non-skills and duplicates | open | 26 (in code; awaiting the operator check) |
| F26 | P1 | Certification descriptions are never rendered | open | 25 (in code; awaiting the operator check) |
| F27 | P1 | The languages paragraph is corrupted and sits inside education | open | 25 (in code; awaiting the operator check) |
| F28 | P2 | Content is over-trimmed and the résumé fills about half a page | open | 25 |
| F29 | P2 | Experience bullets are verbatim facts, not tailored | open | later (no planned ticket; depends on the writer work) |
| F30 | P2 | A non-achievement bullet is rendered | open | 25 (in code; awaiting the operator check) |
| F31 | P2 | The summary is weak and written in first person | open | 29 |
| F32 | P2 | Locations are truncated in the header and positions | open | 25 (in code; awaiting the operator check) |
| F33 | P2 | Project tech-stack lines are missing | open | 26 (in code; awaiting the operator check) |
| F34 | P3 | Minor header and format points | open | 25 |
| F35 | P1 | The letter misses the posting's explicit asks | open | 29 |
| F36 | P2 | The letter spends space on irrelevant detail | open | later (follows the writer brief work) |
| F37 | P2 | Letter and résumé are inconsistent | open | later (follows the writer brief work) |
| F38 | P1 | Timing and location statements are wrong or missing | open | later (needs F16 and F17 first) |
| F39 | P2 | The letter opening is generic | open | later (follows the writer brief work) |
| F40 | P1 | Postings skipped by a bad match are lost permanently | closed (stage 31): skips carry version stamps and are re-evaluated when extractor, matcher, catalog or profile changes | 31 |
| F41 | P1 | Parked applications are reported as applied | reopened: see R2-F8/R2-F10 | 31 |
| F42 | P1 | The form filler reports a stored email as missing | closed (stage 31 phase 4): the label with a non-breaking space is matched; pinned by `test_email_label_nbsp_fills_the_stored_email` | 31 |
| F43 | P1 | Form steps are fragile and an error discards the run's results | reopened: see R2-F8/R2-F10 | 31 |
| F44 | P2 | Each run processes only one posting | closed (stage 31): the run tailors up to `run_max_postings` (default 3) ranked postings | 31 |
| F45 | P2 | Cached documents hide fixes | open | 25 (renderer version in the cache key; awaiting the operator check) |
| F46 | P3 | The run report is incomplete and partly misleading | closed (stage 31 phase 4): report carries dispatched `model_calls`, matched/missing counts, flags, per-posting detail | 31 |
| F47 | P3 | Raw writer output is not saved | closed (stage 31 phase 4): `writer_raw.json` is kept in the posting folder | 31 |
| F48 | P3 | Trace records are inconsistent | closed (stage 31 phase 4): tailoring rows carry `trace_id`, `prompt_version`, UTC `Z` timestamp, node and run id; cache hits have a row | 31 |
| OQ2 | P3 | The 07-run bench stays on the ungated `tailored_files` path, so it does not exercise the document gate | closed (stage 31): 07-run runs the gated `TailoringService` path through the graph; gated cases in `07-run-v3` (gate passed, gate parked, owner revise, final review changes) | 31 |
| OQ3 | P3 | An uncached posting with a gate revision reports 3 calls in `model_calls` (extract, draft, revision) | closed (stage 31 phase 4): `model_calls` = dispatched calls (`CountingLLMPort.dispatched_calls`); a cache hit adds 0 | 31 |
| R2-F1 | P2 | Postings parked before the form show no reason and an empty detail in the run report; the original park reason is lost | partly fixed: precheck parks keep reason; form-parked postings still report `reason: None, detail: ""` (`R3-F19`) | fix-run2-safety-and-hardening + 41 (`R3-F19`) |
| R2-F2 | P2 | The run report lists the same posting twice; postings are not de-duplicated by key | fixed | fix-run2-safety-and-hardening (D7/D8) |
| R2-F3 | P1 | Only 1 of the 3 allowed postings was tailored; unclear whether the others were ineligible or the loop stops after a gate park | open: Run 3 (`RUN_MAX_POSTINGS=3`) stopped after 1 JobSpy page (`10` screened, `1` tailored, `loop_stop=ranked_exhausted`) instead of fetching pages 2–3 (`R3-F16`) | 39 (`R3-F16`) |
| R2-F4 | P1 | Years-of-experience requirements cause most skips (19 of 30 in the first run); the years extraction and threshold need checking | open: Run 3 skipped 8/10 for `hard_years` because `total_experience_months` `.min_months` collapsed year-only spans to `1.2 years` (`R3-F20`) | 39 (`R3-F20`) |
| R2-F5 | P1 | The résumé document gate raises a hard status-mismatch flag: either a true positive on the synthetic CV or a gate false positive | fixed | stage-35-run-reaches-greenhouse-form (D10) |
| R2-F6 | P2 | Résumé PDF: sections after Projects are styled poorly (certifications run together, education degree line is plain with an inline date, languages acceptable) | open (also `R3-F22`: raw `**` on Projects, dangling header `·`, omitted cert) | 40 (`R3-F22`) |
| R2-F7 | P0 | Browser form fill logs the value of each field; a generated site password appeared in an error trace | fixed (verified in Run 3: `traces 40` emitted 0 secrets/OTPs/PII) | fix-run2-safety-and-hardening (D1/D2) |
| R2-F8 | P1 | A browser error before submit escapes as an unhandled error; the posting is not recorded parked or failed and the queue stops | fixed (verified in Run 3: clean exit into `report.json` with `stopped="after_form"`) | fix-run2-safety-and-hardening (D3/D4) |
| R2-F9 | P1 | Automatic account access chose registration on a sign-in page and used a hidden password field; the browser closed before login | fixed in code (live login/MCP mail verification pending Run 4 after `R3-F12`/`R3-F18`) | 36 (visible-only auth classification, LangGraph ToolNode auth/form loop, MCP mail + IMAP fallback, single live BrowserRunSession) |
| R2-F10 | P2 | Resuming after such a crash is unverified and may repeat the registration attempt | open | fix-run2-safety-and-hardening (credential saved before register click; resume unverified) |
| R2-F11 | P1 | Form field ids are positional; a widget inserted between snapshots shares an id with another field and breaks the fill | fixed | 33 (resolved, stage 33: per-document ids, D1/D2) |
| R2-F12 | P2 | `run` does not check the form model setting before starting; a full run would tailor and then fail at the form | fixed (verified in Run 3 startup preflight) | fix-run2-safety-and-hardening (D5) |
| R2-F13 | P2 | Local model errors drop the model's message; only the status code is shown | fixed | fix-run2-safety-and-hardening (D6) |
| R2-F14 | P2 | Labels given by aria-labelledby are not read; fields reach the model without a label | fixed | 33 (resolved, stage 33: aria-labelledby labels, D3) |
| R2-F15 | P1 | Custom dropdowns (react-select on Greenhouse) are treated as text fields with no options; nothing can be selected | fixed | 33 (resolved, stage 33: combobox probe and select, D4/D5/D7/D8) |
| R2-F16 | P1 | The form model gets too little context and fills or selects nothing | fixed | 34 (resolved, stage 34: whole-page call with `form-answers-v3`, D1/D13) |
| R2-F17 | P1 | Answers derivable from the profile (country, region, previous employment, preferred name) are left missing | fixed | 34 (resolved, stage 34: profile resolver, D6–D12) |
| R2-F18 | P1 | Search covers only Indeed, and `run` did not show each posting's form site, and no posting reached a form automatically before Stage 35 | partly fixed: `site=<kind>` prints and posting #10 reached `form` via `run`; search stays Indeed-only and `grnh.se` was missed (`R3-F12`) | stage-35 + 39 (`R3-F12`) |
| CR1-1 | P1 | `PageError` is not a `DomainError`; the graph (`run_graph.py:1372,1450`), the CLI and the terminal menu (`app.py:427`) catch only `DomainError`/`ValueError`/`OSError`, so a browser failure in a form step ends the run without `run.fail` or `report.json` | fixed | fix-run2-safety-and-hardening (owner decision A; red-first tests) |
| CR1-2 | P2 | `FormService` accepts a trace, but `build_forms_container` (`bootstrap.py:436`) does not pass it, so `form_field_bypass` events for hard PII are never written in a real run | fixed | fix-run2-safety-and-hardening (owner decision A; red-first tests) |
| CR1-3 | P1 | `ChromePage` lets raw vendor errors escape: `launch` (`goto`), `submitted` (closed page), `auth` and `enter_code` (`inner_text`, `count`), and `_settle` plus the `snapshot` retry wait, which catch only timeouts | fixed | fix-run2-safety-and-hardening (owner decision A; red-first tests) |
| CR1-4 | P1 | `FormError` built from a browser error carries up to 160 characters of vendor text (two copies in `_job_search.py:325,368`); messages must carry codes only | fixed | fix-run2-safety-and-hardening (owner decision A; red-first tests) |
| CR1-5 | P2 | `TracePublisher._emit` (`llm_trace.py:547,555`) swallows `asyncio.CancelledError`, breaking task cancellation | open | later |
| CR1-6 | P3 | `SubmissionGate`: a per-posting grant survives a final-review off/on toggle; automatic authorization itself is revoked at once because `dispatch` re-reads the setting | open | later |
| CR1-7 | P3 | The hard-PII pattern `_HARD` (`fill.py:15`) has duplicate and covered alternatives (`ssn` twice, `sin number`, `social insurance number`, `security clearance`) | open | later |
| CR1-8 | P3 | The run setup in `_job_search.py` and `app.py` sets `form=_pipeline_form(...)` and then `_with_interrupts(...)`; the interactive path never calls `ports.form`, so the first binding is dead and the block is duplicated | open | later |
| CR1-9 | P3 | Seven `# type: ignore` in `run_graph.py` (lines 350, 351, 391, 489, 1378, 1396, 1397) have no stated reason; the annotations should be narrowed instead | open | later |
| CR1-10 | P3 | `app_state.json` is written in place (`O_TRUNC`), not by temp file and `os.replace`; an interrupted write loses only the last title and location defaults | open | later |
| CR1-11 | P3 | Four `except Exception: pass` in `llm_trace.py` (486, 523, 614, 652) drop trace events with no count of what was dropped | open | later (add a dropped-event counter; tracing must not fail the run) |
| CR1-12 | — | Suspected PII echo in the terminal menu on an invalid profile edit | not an issue (confirmed in Run 3: echoed code only) | — |
| R3-F1 | P0 | `budget.py` 2-chars/token estimate (2.4x overestimate) shrinks `output_budget` to `5299`, truncating master résumé extraction mid-JSON | open | 37 ([project-status.md](./project-status.md#r3-f1-p0--prompt-token-overestimate-truncates-master-résumé-extraction)) |
| R3-F2 | P1 | `resume_parser.py` masks `output_limit_reached` as `schema_validation`; `ollama.py` drops Pydantic `loc`/`type`; `TraceAttempt.fail` omits token counts | open | 37 |
| R3-F3 | P2 | `python -m job_automation load` prints raw Python traceback on `DomainError`/`LLMError` | open | 37 |
| R3-F4 | P1 | Intake stored country-only header location; `gaps` excludes `city` and `profile` has no `region` (state/province) prompt | open | 37 |
| R3-F5 | P2 | `resume-extraction-v11` emits `6,367` output tokens (`140.3 s`) via forced `null` schema keys and skill duplication | open | 38 |
| R3-F6 | P1 | 9/12 PDF skill categories lost, `\u007f` glyph leaked, wrapped/slashed skills split into broken fragments (`188` total; reopens `F24`/`F25`) | open | 38 |
| R3-F7 | P1 | `projects[*].tech_stack` captures `date · repo` header instead of `Technologies:` line (reopens `F33`) | open | 38 |
| R3-F8 | P1 | `education[0].credential`, `positions[0].location`, and `credentials[0].issuer` dropped vs explicit PDF text | open | 38 |
| R3-F9 | P0 | Planned/unverified skills explicitly disclaimed in PDF promoted into confirmed `Candidate.skills` and tailored `resume.pdf` | open | 38 |
| R3-F10 | P1 | Explicit `Status:` prototype/active-dev disclaimers dropped from employment and projects | open | 38 |
| R3-F11 | P1 | Entire `TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT` section omitted; CPD study bullets handled inconsistently | open | 38 |
| R3-F12 | P1 | `SITE_SUFFIXES` misses `grnh.se` (Greenhouse short-link) and 8+ live ATS domains (`icims.com`, `bamboohr.com`, `dayforcehcm.com`, `workable.com`, `sapsf.eu`, `ocs.oraclecloud.com`, `applytojobs.ca`, `recruiterbox.com`) | open | 39 |
| R3-F13 | P3 | `counts` lacks `duplicates` counter explaining `screened=30` vs `27` printed rows | open | 39 |
| R3-F14 | P1 | Tailoring résumé renderer fabricates `"Jan"` on year-only employment dates (`"2025"` -> `"Jan 2025"`) | open | 40 |
| R3-F15 | P1 | Concise ~203-word letter parked on `DOCS:letter_length` (`230–320`), invented commute openness (`F38`), and roles 2–3 hit `position_fallback` (`F29`) | open | 40 |
| R3-F16 | P1 | `RUN_MAX_POSTINGS=3` stops after 1 JobSpy page (`10` screened, `1` tailored, `loop_stop=ranked_exhausted`) instead of paging 2–3 (`R2-F3`) | open | 39 |
| R3-F17 | P2 | `counts.parked` double-counts 1 posting (`parked=2` for `tailored=1`) across doc-gate + form parks | open | 41 |
| R3-F18 | P1 | Cookie banner blocks external ATS; `_NEXT` matches `"Save"` on 0 fields; `FormService.fill` loops `MAX_PAGES=15` with 0 progress guard | open | 41 |
| R3-F19 | P1 | `_form_trace` omits `ts`/`workflow`/`trace_meta` (15 blank `form_page_answer` rows); form-parked posting has `reason: None, detail: ""` (`R2-F1`) | open | 41 |
| R3-F20 | P1 | `8/10` live postings skipped for `hard_years`; `total_experience_months` `.min_months` collapsed year-only spans to `1.2 years` (`R2-F4`) | open | 39 |
| R3-F21 | P2 | `tailoring-draft-v4` drops 23 of 31 candidate facts (`fact_count=8, facts_dropped=23`) inside `16,384` `num_ctx` (`F14`) | open | 40 |
| R3-F22 | P1 | Tailored `resume.pdf` prints raw `**...**` on Projects, wraps header URL leaving dangling `·`, renders plain Education (`R2-F6`), omits cert | open | 40 |
| R3-F23 | P1 | `job-model-extract-v7` missed 5 explicit JD skills, hallucinated `sponsorship: "not_offered"`, leaked metadata into `requirements[]`, left `countries: []` | open | 39 |

## Blocker policy

Status: deferred to a separate future ticket (approved target policy, H5; not implemented).

Planned behaviour when a posting or application step needs something the pipeline must not do on its own:

- Video interview required: `SKIP_JOB`.
- Payment required: `SKIP_JOB`.
- Identity verification required: `ASK_USER`, with the application parked until the owner decides.

Until the rules exist, such cases are handled by hand following the runbook.
