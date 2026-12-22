# Known issues

Open defects of the job applier, and defects fixed in code whose live check is still pending. A row is removed once a live run confirms its fix. Last checked against the code on 2026-12-19. The **Ticket** column names the v1 ticket that owns the row (see the roadmap in the README): a plain ticket id fixes it; *45j (confirms)* means the fix is already in code and the live evaluation in 45j confirms or reopens it; *post-v1* rows stay open after v1.

## How a row is added and closed

- **From the run diary.** Every `load` and `run` writes an anonymized entry to `docs/run-diary/YYYY-MM.md` (see `docs/runbook.md`). An issue entry there carries the step, failure code, source site and a fingerprint. When the same fingerprint repeats, or one failure ends a run, add a row here: *did* is the command and step, *expected* is the outcome that command promises, *actual* is what the diary recorded (code, step, field). Keep the diary's anonymization: board slug only, no company, job title, URL or personal values.
- **Status** is `open` or `fixed in code, live check pending`. A partial fix stays `open` and is described in the fix column.
- **Fix.** Whoever fixes an item fills the fix column with a one-line summary and the commit (`—` while nothing is fixed).

## Open defects

| ID | Priority | Ticket | Did | Expected | Actual | Status | Fix |
|---|---|---|---|---|---|---|---|
| S-1 | P1 | 45j (confirms) | `load`, résumé revision and form writing with the NVIDIA provider | No name, contact detail or profile link in a request | The contact header, or an address line the scrubber missed, was sent | fixed in code, live check pending | The header is not sent, later requests omit it, and an egress guard masks known identifiers (`cbe0b88`) |
| S-2 | P1 | 45j (confirms) | Fill legal, combined, consent, attestation, salary or radio questions | Confirmed facts only, else the user | Defaults and wrong combined answers; salary got the province; several sensitive labels and checkboxes were open to a model | fixed in code, live check pending | Fail-closed rules; models cannot set checkboxes or radios (`7b9822b`) |
| S-3 | P1 | 45j (confirms) | Model-run sign-in tools and submit detection on a Greenhouse page | No model click sends an application; only a new confirmation counts | A final submit control could be clicked; any visible "thank you" counted | fixed in code, live check pending | Final-page clicks are refused; confirmation must be new (`7b9822b`) |
| S-4 | P1 | 45j (confirms) | Unbounded `run` reaching the form tool loop | The loop runs | Crashed: the loop inherited the run's sync checkpointer | fixed in code, live check pending | The loop compiles without a checkpointer (`7b9822b`) |
| R2-F18 | P1 | 45a | `run` without `--greenhouse-board` | Search uses Greenhouse first | Search defaults to Indeed | fixed in code, live check pending | `run` without a board searches the shipped Greenhouse catalog (`eeb2040`); the live check needs a confirmed profile |
| 45a-F1 | P3 | 45d | `run --max-postings N --no-submit` without `--greenhouse-board` | The bounded run searches the catalog | Stops with `run:invalid_document_run` before search (fails closed) | open | — |
| 44d-11 | P3 | 45c | Match a posting with a required skill the profile holds for too few years (0 of 5 groups met) | The skip reason tells too few years from missing skills | `reason: hard_years` with only `required groups 0/5` | fixed in code, live check pending | The detail now lists `too few years: ...` and `missing skills: ...`; the reason stays `hard_years` |
| 45b-1 | P1 | 45h | Open the form of a posting whose board uses its own careers site (the embed form URL) | The form opens and is filled | `ChromePage.launch` accepts only `/{board}/jobs/{id}` on Greenhouse, so it stops with `unexpected_destination`; the hosted job page redirects to the employer for all such boards (measured 2026-12-22) | open | — |
| 44d-2 | P3 | 45d | Press Ctrl-C at document review in a bounded run | Advice that bounded runs accept | `stopped: paused` with a `--resume` hint, which bounded runs reject | open | — |
| 44d-3 | P3 | 45d | Bounded mixed cohort where a gate-parked posting is recorded last | `next_step` reflects the form an earlier posting opened | `next_step` says "No form was opened" | open | — |
| CR1-5 | P2 | 45d2 | Cancel a run while a trace event is emitted | `asyncio.CancelledError` propagates | `TracePublisher._emit` (`llm_trace.py`) swallows it | open | — |
| CR1-10 | P3 | 45d2 | Save the app state | Write a temp file, then `os.replace` | `app_state.json` is written in place (`O_TRUNC`) | open | — |
| CR1-11 | P3 | 45d2 | Drop a trace event on a write failure | Dropped events are counted | Four `except Exception: pass` in `llm_trace.py` drop events without a counter | open | — |
| CR1-6 | P3 | 45f | Turn final review off and on during a run | The per-posting Submit grant is revoked | The grant survives the toggle (the automatic sign-in grant is still revoked on `dispatch`) | open | — |
| 44d-1 | P2 | 45f | Press Submit by hand during a bounded form fill | A human-takeover outcome | The run ends as `error` (`unexpected_destination:snapshot`), posting `failed` | open | — |
| 44d-4 | P2 | 45g | Answer the sponsorship question with work authorization `authorized=False` and `requires_sponsorship` unset | The question is asked once per country and the answer saved; the posting parks only while unanswered (decided 2026-12-19; never a default) | Answered "No"; a country with no entry also got a default answer | open | The default answers are gone: the posting parks for the user (commit 7b9822b, live check pending). Asking once per country and saving the answer is still to do |
| 44d-5 | P3 | 45h | Pick the phone dial code on a Greenhouse form | The exact option is confirmed | A compact "+1" display is accepted as committed, so a misclick onto another "+1" option would go undetected (`chrome_page.py` `_shows_choice`) | open | — |
| 44e-1 | P2 | 45h | Bounded `run --provider nvidia --greenhouse-board gitlab --no-submit` on a posting whose required **Location (City)** is a geocoded type-ahead | The city is filled and the form goes on | The type-ahead offers 0 suggestions for the typed value, so the fill raises `option_not_found` and the posting is parked as `form:option_not_found` (live 2026-12-19, field id `f7`). The run itself ends normally | open | Park only; the fill is not fixed (`4789ee8`) |
| 44e-2 | P3 | 45h | Bounded `run --provider nvidia --greenhouse-board tailscale --no-submit` on a posting where the model picks a form field id | The picked field is on the page | The model sometimes names a field the page cannot locate (`field_missing`), and the diary entry has no label on this toolbox path. The posting is parked as `form:field_missing` and the run ends normally (live 2026-12-19, 1 of 2 runs) | open | Park only (`4789ee8`) |
| F15 | P1 | 45i | Rank candidate evidence against a posting | Relevance reflects what the requirements mean | Relevance is literal word overlap against a few requirement lines | open | Partial: optional kin-term expansion; still word overlap (`922aeef`, PR #39) |
| F16 | P1 | 45i | Tailor documents for a posting | Administrative and experience requirements of the posting are kept for tailoring | They are removed before tailoring | open | — |
| F17 | P1 | 45i | Load a résumé | The candidate profile holds commute, relocation and in-person preferences | The profile has none; they live only in job preferences and are not inferred from the résumé (see F38) | open | — |
| F19 | P1 | 45i | Tailor documents for a posting | True writer bullets survive the grounding check | Writer bullets are discarded by the grounding check | open | Partial: the per-bullet drop remains; an emptied position falls back to its top fact (`922aeef`, PR #39) |
| F22 | P2 | 45i | Check tailored documents | Grounding is checked against the confirmed profile | Grounding was checked against the trimmed selection | open | Partial: profile text is used for grounding; bullets are still checked against the selected evidence (`922aeef`, PR #39) |
| F23 | P2 | 45i | Write a cover letter | The letter keeps its length and paragraph shape | Length was enforced only as a flag; a one-paragraph letter is still only a soft `letter_shape` flag (seen again on 2026-12-18, see 44d-8) | open | Partial: `letter_length` is a hard flag outside 170–400 words, both ends (`bad3041`, PR #61) |
| F35 | P1 | 45i | Write a cover letter | The letter answers the posting's explicit asks | It misses them | open | — |
| F38 | P1 | 45i | Write a cover letter | Timing and location statements are correct | They are wrong or missing | open | Partial: `commute_unconfirmed` hard flag and a relative-month check (`444a125`); timing and location facts are still absent (needs F16 and F17) |
| F45 | P2 | 45i | Rerun after a renderer fix | New documents reflect the fix | Cached documents hid fixes | open | Partial: the renderer version is part of the cache key; awaiting a live check; commit not recorded |
| 44d-8 | P2 | 45i | Write an NVIDIA cover letter | Four paragraphs without a repeated sentence | Every paragraph opens with the same "I am applying for … at <company>." sentence (twice in paragraph 1) and the letter has 3 paragraphs; only the soft `letter_shape` flag fires. A deterministic duplicate-sentence check (0 model calls) would catch it | open | — |
| F25 | P1 | 45i2 | Load a résumé | The stored skill list holds only skills, without duplicates | It contains non-skills and duplicates | open | Partial: junk filter; duplicate removal unverified (`0d885dd`, PR #36) |
| F28 | P2 | 45i2 | Render a tailored résumé | The résumé fills the page with relevant content | Content is over-trimmed and fills about half a page | open | — |
| F29 | P2 | 45i2 | Tailor documents for a posting | Experience bullets are tailored to the posting | Bullets are verbatim facts | open | Partial: the writer rewrites one bullet per fact; how verbatim it stays is unmeasured; commit not recorded |
| F31 | P2 | 45i2 | Tailor documents for a posting | A strong summary, not in the first person | The summary is weak and written in the first person | open | — |
| F36 | P2 | 45i2 | Write a cover letter | Only relevant detail | The letter spends space on irrelevant detail | open | — |
| F37 | P2 | 45i2 | Tailor a letter and a résumé | The two documents agree | They are inconsistent | open | — |
| F39 | P2 | 45i2 | Write a cover letter | A posting-specific opening | The opening is generic | open | — |
| 44d-9 | P3 | 45i2 | Render the skills of a tailored résumé | **Databases** holds databases only; **Other** is not a catch-all | Non-database items (dataset splitting, a document-OCR service) land under **Databases**; **Other** collects unrelated terms | open | — |
| F13 | P0 | 45j (confirms) | Tailor documents for a posting | The writer sees the job description | The writer did not see the job description | fixed in code, live check pending | The writer gets the extracted posting brief; live quality unproven (`922aeef`, PR #39) |
| F14 | P0 | 45j (confirms) | Tailor documents for a posting | The most relevant candidate facts reach the writer | The most relevant facts were cut before the writer saw them | fixed in code, live check pending | Relevance-ranked facts; low-ranked items are dropped whole (`922aeef`, PR #39) |
| F20 | P1 | 45j (confirms) | Check tailored documents | A project is attributed to the employer it belongs to | Project-to-employer attribution was not checked | fixed in code, live check pending | `project_attribution` hard flag (`264ecca`, PR #40) |
| F21 | P1 | 45j (confirms) | Check a cover letter | A letter that admits a career gap is flagged | Gap admission was not detected | fixed in code, live check pending | `gap_admission` hard flag (`264ecca`, PR #40) |
| F24 | P1 | 45j (confirms) | Render a tailored résumé | Skills are grouped by kind | Skill groups were scrambled (residual grouping: 44d-9) | fixed in code, live check pending | Skill groups rebuilt from the skill catalog (`0d885dd`, PR #36) |
| F26 | P1 | 45j (confirms) | Render a résumé | Certification descriptions are rendered | They were never rendered | fixed in code, live check pending | Certifications rendered with descriptions (`27b68d2`, PR #35) |
| F27 | P1 | 45j (confirms) | Render a résumé | Languages are a separate, intact section | The Languages paragraph was corrupted and sat inside Education | fixed in code, live check pending | Separate Languages section (`27b68d2`, PR #35) |
| F30 | P2 | 45j (confirms) | Render a résumé | Only achievement bullets are rendered | A status-only bullet was rendered | fixed in code, live check pending | Status-only bullets are dropped (`27b68d2`, PR #35) |
| F32 | P2 | 45j (confirms) | Render a résumé | Full locations in the header and positions | Locations were truncated | fixed in code, live check pending | Full locations rendered (`27b68d2`, PR #35) |
| F33 | P2 | 45j (confirms) | Render a résumé | Project tech-stack lines are shown | They were missing | fixed in code, live check pending | Tech-stack lines rendered (`0d885dd`, PR #36) |
| 44d-6 | P1 | 45j (confirms) | `load` a four-section résumé with the NVIDIA provider | The profile is saved | The Experience section call sometimes runs about 65–70 s and fails `schema_validation` (likely runaway output near the 8,192-token cap); with `_MAX_CALLS = 4` there is no spare retry, so `load` falls back to role evidence and stops with `candidate:role_review_required` (2 of 3 live loads on 2026-12-18). The run diary now records the section and completion tokens | fixed in code, live check pending | The Experience section is retried once at half the output cap (`_MAX_CALLS` 5); the role-evidence fallback is unchanged (`53bc740`). A live `load` on 2026-12-19 saved the profile in 4 calls with no stop, but the retry did not fire, so it is still untried live |
| 44d-13 | P1 | 45j (confirms) | Bounded `run --provider nvidia` on `affirm` and `tailscale`, step `tailor` | The cover-letter PDF renders, or the posting is parked and the run goes on | Twice on 2026-12-18 the letter PDF was refused for a character outside its charset (`ValueError: run:pdf_failed:charset` at `pdf_writer.py` `_check`, diary fingerprint `28b2fb9e`). The posting is `failed` and the run stops with `error` | fixed in code, live check pending | Typographic characters outside the PDF charset are folded to ASCII by a closed table; other characters park the posting as `tailor:pdf_charset` (`ac1bad6`, `4789ee8`) |
| CR1-7 | P3 | 45l | Check a form value for hard PII | One minimal hard-PII pattern | The `_HARD` regex (`fill.py`) has duplicate and overlapping alternatives | open | — |
| CR1-9 | P3 | 45l | Type-check `run_graph.py` | Each `# type: ignore` states its reason, or a narrow annotation replaces it | Seven `# type: ignore` lack a reason | open | — |
| F34 | P3 | post-v1 | Render a résumé | A clean header and format | Minor header and format points remain | open | — |

## Deferred (paused or frozen for v1)

Not worked on in v1, because the provider is paused or the feature is frozen. Kept so the facts are not lost.

| ID | Priority | Did | Expected | Actual | Status | Fix |
|---|---|---|---|---|---|---|
| R2-F10 | P2 | Resume a run after a crash during site registration on a form | Registration is not repeated | Unverified; registration may be repeated (sign-in flows are frozen for v1.0) | open | — |
| P-1 | P2 | `load` a multi-page résumé on the Groq free tier | The profile is saved | The tier allows 8,000 tokens per minute; the third section call gets HTTP 429, reported as `resume:transport`, and a rerun hits the same limit | open (Groq paused) | — |
| P-2 | P2 | `load` a résumé on local Ollama `qwen3.5:9b` | Education and credentials are extracted | The profile section returns none; NVIDIA returns both on the same résumé | open (Ollama paused) | — |

## Planned blocker policy

Planned behaviour when a posting or an application step requires an action the pipeline must not take on its own:
- Video interview required: `SKIP_JOB`.
- Payment required: `SKIP_JOB`.
- Identity verification required: `ASK_USER` (the posting is parked until the user decides).
