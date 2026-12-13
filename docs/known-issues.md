# Known issues

Backlog taken from the first end-to-end audit of the local pipeline. Each row is a one-line paraphrase. Status values: `open`, `partly fixed`, `fixed`; a row is `fixed` only with audit or later-ticket evidence, otherwise it stays `open`. Target is the planned ticket number (24-31) or `later` with a reason.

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
| F41 | P1 | Parked applications are reported as applied | closed (stage 31): `posting_outcomes` records `parked`; a parked posting is offered by `resolve`, never reported as applied | 31 |
| F42 | P1 | The form filler reports a stored email as missing | closed (stage 31 phase 4): the label with a non-breaking space is matched; pinned by `test_email_label_nbsp_fills_the_stored_email` | 31 |
| F43 | P1 | Form steps are fragile and an error discards the run's results | closed (stage 31): an error keeps skips and outcomes, records the posting `failed`, and `run --resume` re-runs it (cap 3, then parked `RETRY_LIMIT`) | 31 |
| F44 | P2 | Each run processes only one posting | closed (stage 31): the run tailors up to `run_max_postings` (default 3) ranked postings | 31 |
| F45 | P2 | Cached documents hide fixes | open | 25 (renderer version in the cache key; awaiting the operator check) |
| F46 | P3 | The run report is incomplete and partly misleading | closed (stage 31 phase 4): report carries dispatched `model_calls`, matched/missing counts, flags, per-posting detail | 31 |
| F47 | P3 | Raw writer output is not saved | closed (stage 31 phase 4): `writer_raw.json` is kept in the posting folder | 31 |
| F48 | P3 | Trace records are inconsistent | closed (stage 31 phase 4): tailoring rows carry `trace_id`, `prompt_version`, UTC `Z` timestamp, node and run id; cache hits have a row | 31 |
| OQ2 | P3 | The 07-run bench stays on the ungated `tailored_files` path, so it does not exercise the document gate | closed (stage 31): 07-run runs the gated `TailoringService` path through the graph; gated cases in `07-run-v3` (gate passed, gate parked, owner revise, final review changes) | 31 |
| OQ3 | P3 | An uncached posting with a gate revision reports 3 calls in `model_calls` (extract, draft, revision) | closed (stage 31 phase 4): `model_calls` = dispatched calls (`CountingLLMPort.dispatched_calls`); a cache hit adds 0 | 31 |

## Blocker policy

Status: not implemented; rules land in the next ticket that touches forms.

Planned behaviour when a posting or application step needs something the pipeline must not do on its own:

- Video interview required: `SKIP_JOB`.
- Payment required: `SKIP_JOB`.
- Identity verification required: `ASK_USER`, with the application parked until the owner decides.

Until the rules exist, such cases are handled by hand following the runbook.
