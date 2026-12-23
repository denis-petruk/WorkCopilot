# Known issues

Open defects, and defects fixed in code that a live run has not confirmed yet. Last checked on 2026-12-22 against [the live run](proof.md), which used a stand-in site. A row is removed when a live run confirms its fix. The **Area** column matches the [roadmap](roadmap.md). *Live check* means the fix is in the code and only the confirmation is missing.

## How a row is added and closed

- **From the run diary.** Every upload and search round writes an anonymized entry to the private `<app_data_root>/run-diary/` (see `docs/runbook.md`). An issue entry there carries the step, failure code, and source site. When the same issue repeats, or one failure ends a run, add a row here: *did* is the step, *expected* is the outcome that step promises, *actual* is what the diary recorded (code, step, field). Keep the diary's anonymization: a short hash only, no company, job title, URL or personal values.
- **Status** is `open` or `fixed in code, live check pending`. A partial fix stays `open` and is described in the fix column.
- **Fix.** Whoever fixes an item fills the fix column with a one-line summary and the commit (`—` while nothing is fixed).

## Open defects

| ID | Priority | Area | Did | Expected | Actual | Status | Fix |
|---|---|---|---|---|---|---|---|
| R-1 | P1 | Live check | Write documents for three real postings, read only | Each sentence is true and said once | One letter repeated its whole text; two claimed experience the profile does not hold | fixed in code, live check pending | Every sentence must consist of words from a confirmed fact, and each fact is used once (`33db284`, `6ad1310`). The live run used the code before these changes |
| R-2 | P1 | Live check | Match postings whose required skills were not read | Such a posting is not treated as a full match | Two weak fits scored full coverage | fixed in code, live check pending | The posting is read once more, then set aside (`4683039`) |
| R-3 | P1 | Writing | Read required skills from postings the app was not tuned on | At least 0.80 are found | 0.71 on average over three held-out runs at `70c291a` | open | Partial: more headings are recognised (`11901e4`) |
| R-4 | P2 | Matching | Search with a profile outside software | Related skill names are recognised | The catalog shipped 22 names, all from software, so good matches were missed | fixed in code, live check pending | 359 names, deepest in AI and software, with a smaller set for marketing, design, support, finance and operations (`1f2c7e7`) |
| R-5 | P2 | Polish | Write documents for real postings | Project lines are whole and appear once; skills are kept | Project lines were duplicated and cut off; skills were dropped | open | Not checked again since the live run |
| R-6 | P3 | Writing | Ask for a rewrite | The new text differs | The model returned the same letter | open | The page now says the text did not change (`7004dc4`) |
| S-1 | P1 | Live check | `load`, résumé revision and form writing with the NVIDIA provider | No name, contact detail or profile link in a request | The contact header, or an address line the scrubber missed, was sent | fixed in code, live check pending | Only work lines are sent, after the owner has seen them; later requests omit the header, and an egress guard masks known identifiers (`cbe0b88`, `fc301e2`). The live run found 0 identifiers in 120 requests, for one invented résumé. One without section headings has not been checked live |
| S-2 | P1 | Live check | Fill legal, combined, consent, attestation, salary or radio questions | Confirmed facts only, else the user | Defaults and wrong combined answers; salary got the province; several sensitive labels and checkboxes were open to a model | fixed in code, live check pending | Fail-closed rules; models cannot set checkboxes or radios (`7b9822b`). Salary, an attestation and an office question went to the person in the live run. The combined legal questions have not been checked live |
| S-3 | P1 | Live check | Model-run sign-in tools and submit detection on a Greenhouse page | No model click sends an application; only a new confirmation counts | A final submit control could be clicked; any visible "thank you" counted | fixed in code, live check pending | Final-page clicks are refused; confirmation must be new (`7b9822b`). Submit detection worked in the live run. The sign-in tools have since been removed |
| A-1 | P1 | Live check | A run while the model service returns HTTP 429 | The run waits; the posting keeps its retries | Four runs parked the posting for good as `RETRY_LIMIT` | fixed in code, live check pending | Typed, retried, never counted against a posting (`0cc2394`). Two HTTP 502 answers were retried in the live run. A 429 has not been checked live |
| A-4 | P2 | Loop | `auto` over the whole board catalog | Each round reads only what changed | Every round lists every board again, which invites HTTP 429 | open | `Retry-After` is honoured up to 10 s per request and unread boards are counted |
| 44d-11 | P3 | Matching | Match a posting with a required skill the profile holds for too few years (0 of 5 groups met) | The skip reason tells too few years from missing skills | `reason: hard_years` with only `required groups 0/5` | fixed in code, live check pending | The detail now lists `too few years: ...` and `missing skills: ...`; the reason stays `hard_years` |
| 45b-1 | P1 | Forms | Open the form of a posting whose board uses its own careers site (the embed form URL) | The form opens and is filled | `ChromePage.launch` accepts only `/{board}/jobs/{id}` on Greenhouse, so it stops with `unexpected_destination`; the hosted job page redirects to the employer for all such boards (measured 2026-12-22) | fixed in code, live check pending | The embed form of the matching board and posting is accepted (`9fa6bf0`) |
| CR1-11 | P3 | Reliability | Drop a trace event on a write failure | Dropped events are counted | `append_private` (`trace_sink.py`) drops a row it cannot write, without a counter | open | — |
| 44d-5 | P3 | Forms | Pick the phone dial code on a Greenhouse form | The exact option is confirmed | A compact "+1" display is accepted as committed, so a misclick onto another "+1" option would go undetected (`chrome_page.py` `_shows_choice`) | open | — |
| 44e-1 | P2 | Forms | A form run on the `gitlab` board, on a posting whose required **Location (City)** is a geocoded type-ahead | The city is filled and the form goes on | The type-ahead offers 0 suggestions for the typed value, so the fill raises `option_not_found` and the posting is parked as `form:option_not_found` (live 2026-12-19, field id `f7`). The run itself ends normally | fixed in code, live check pending | The city name is typed and only a suggestion matching city, region and country is chosen (`tests/infrastructure/browser/test_chrome_page_location.py`); otherwise the open form goes to the owner with the field listed, not parked |
| F15 | P1 | Writing | Rank candidate evidence against a posting | Relevance reflects what the requirements mean | Relevance is literal word overlap against a few requirement lines | open | Partial: optional kin-term expansion; still word overlap (`922aeef`, PR #39) |
| F16 | P1 | Writing | Tailor documents for a posting | Administrative and experience requirements of the posting are kept for tailoring | They are removed before tailoring | open | — |
| F17 | P1 | Writing | Load a résumé | The candidate profile holds commute, relocation and in-person preferences | The profile has none; they live only in job preferences and are not inferred from the résumé (see F38) | open | — |
| F19 | P1 | Writing | Tailor documents for a posting | True writer bullets survive the grounding check | Writer bullets are discarded by the grounding check | open | Partial: true rewording passes more often and an unsupported ending is cut instead of the bullet; other unsupported bullets are left out |
| F22 | P2 | Writing | Check tailored documents | Grounding is checked against the confirmed profile | Grounding was checked against the trimmed selection | open | Partial: prose is checked against the profile entries chosen for the job; a bullet against the one fact it cites |
| T-1 | P2 | Writing | Check a sentence that swaps the words of one fact | A false sentence is dropped | Sentences made only of one fact's own words can pass: "Tracked 14 warehouse teams" from "a tracking API used by 14 warehouse teams", or a certificate issuer named as a place of work | open | The check compares words and patterns, not meaning. 34 of 821 invented claims pass, 24 of them of this kind; read each document before approving it |
| F23 | P2 | Writing | Write a cover letter | The letter keeps its length and paragraph shape | Length was enforced only as a flag, and a one-paragraph letter passes | open | Partial: outside 60–400 words the letter is rewritten once (then 45 is enough), else the job is skipped; the paragraphs are the writer's own |
| F35 | P1 | Writing | Write a cover letter | The letter answers the posting's explicit asks | It misses them | open | — |
| F38 | P1 | Writing | Write a cover letter | Timing and location statements are correct | They are wrong or missing | open | Partial: sentences about commuting, relocation or an unknown date are dropped; timing and location facts are still absent (needs F16 and F17) |
| F45 | P2 | Writing | Rerun after a renderer fix | New documents reflect the fix | Cached documents hid fixes | open | Partial: the renderer version is part of the cache key; awaiting a live check; commit not recorded |
| 44d-8 | P2 | Writing | Write an NVIDIA cover letter | Four paragraphs without a repeated sentence | Every paragraph opens with the same "I am applying for … at <company>." sentence (twice in paragraph 1) and the letter has 3 paragraphs | fixed in code, live check pending | Code writes the one opening line and removes repeated sentences and facts (`tailoring/domain/truth.py`). The live run used the code before the last writing changes |
| F25 | P1 | Polish | Load a résumé | The stored skill list holds only skills, without duplicates | It contains non-skills and duplicates | open | Partial: junk filter; duplicate removal unverified (`0d885dd`, PR #36) |
| F28 | P2 | Polish | Render a tailored résumé | The résumé fills the page with relevant content | Content is over-trimmed and fills about half a page | open | — |
| F31 | P2 | Polish | Tailor documents for a posting | A strong summary, not in the first person | The summary is weak and written in the first person | open | One summary still read like a letter in the live run |
| F36 | P2 | Polish | Write a cover letter | Only relevant detail | The letter spends space on irrelevant detail | open | — |
| F37 | P2 | Polish | Tailor a letter and a résumé | The two documents agree | They are inconsistent | open | — |
| F39 | P2 | Polish | Write a cover letter | A posting-specific opening | The opening is generic | open | — |
| 44d-9 | P3 | Polish | Render the skills of a tailored résumé | **Databases** holds databases only; **Other** is not a catch-all | Non-database items (dataset splitting, a document-OCR service) land under **Databases**; **Other** collects unrelated terms | open | — |
| F13 | P0 | Live check | Tailor documents for a posting | The writer sees the job description | The writer did not see the job description | fixed in code, live check pending | The writer gets the extracted posting brief; live quality unproven (`922aeef`, PR #39) |
| F14 | P0 | Live check | Tailor documents for a posting | The most relevant candidate facts reach the writer | The most relevant facts were cut before the writer saw them | fixed in code, live check pending | Relevance-ranked facts; low-ranked items are dropped whole (`922aeef`, PR #39) |
| F20 | P1 | Live check | Check tailored documents | A project is attributed to the employer it belongs to | Project-to-employer attribution was not checked | fixed in code, live check pending | A sentence that names an employer may rest only on that employer's facts |
| F21 | P1 | Live check | Check a cover letter | A sentence that admits a gap does not reach the letter | Gap admission was not detected | fixed in code, live check pending | Such a sentence is dropped by the truth check |
| F24 | P1 | Live check | Render a tailored résumé | Skills are grouped by kind | Skill groups were scrambled (residual grouping: 44d-9) | fixed in code, live check pending | Skill groups rebuilt from the skill catalog (`0d885dd`, PR #36) |
| F26 | P1 | Live check | Render a résumé | Certification descriptions are rendered | They were never rendered | fixed in code, live check pending | Certifications rendered with descriptions (`27b68d2`, PR #35) |
| F27 | P1 | Live check | Render a résumé | Languages are a separate, intact section | The Languages paragraph was corrupted and sat inside Education | fixed in code, live check pending | Separate Languages section (`27b68d2`, PR #35) |
| F30 | P2 | Live check | Render a résumé | Only achievement bullets are rendered | A status-only bullet was rendered | fixed in code, live check pending | Status-only bullets are dropped (`27b68d2`, PR #35) |
| F32 | P2 | Live check | Render a résumé | Full locations in the header and positions | Locations were truncated | fixed in code, live check pending | Full locations rendered (`27b68d2`, PR #35) |
| F33 | P2 | Live check | Render a résumé | Project tech-stack lines are shown | They were missing | fixed in code, live check pending | A project's tool line is its grounded skills |
| 44d-6 | P1 | Live check | `load` a four-section résumé with the NVIDIA provider | The profile is saved | The Experience section call sometimes runs about 65–70 s and fails `schema_validation` (likely runaway output near the 8,192-token cap); with `_MAX_CALLS = 4` there is no spare retry, so `load` falls back to role evidence and stops with `candidate:role_review_required` (2 of 3 live loads on 2026-12-18). The run diary now records the section and completion tokens | fixed in code, live check pending | The role-evidence fallback and the halved retry are gone: each part is asked at most twice, then `load` stops with `resume:schema_validation` |
| 44d-13 | P1 | Live check | A run on two boards, step `tailor` | The cover-letter PDF renders, or the posting is parked and the run goes on | Twice on 2026-12-18 the letter PDF was refused for a character outside its charset (`ValueError: run:pdf_failed:charset` at `pdf_writer.py` `_check`, diary fingerprint `28b2fb9e`). The posting is `failed` and the run stops with `error` | fixed in code, live check pending | Typographic characters outside the PDF charset are folded to ASCII by a closed table; a model sentence with any other such character is dropped, and a document that still cannot be printed skips the job as `not_printable` |
| CR1-7 | P3 | Cleanup | Check a form value for hard PII | One minimal hard-PII pattern | The `_HARD` regex (`fill.py`) has duplicate and overlapping alternatives | open | — |
| F34 | P3 | Later | Render a résumé | A clean header and format | Minor header and format points remain | open | — |

## Settled on 2026-12-23

These rows were about code that is gone: the form tool loop (S-4, 44e-2), reopening parked postings (A-2), resuming a run (A-3, 44d-3), `app_state.json` (CR1-10), asking about sponsorship during a run (44d-4), untyped `run_graph.py` comments (CR1-9), typing the notice period (W-1: it is now left to you) and asking about reposts (W-2: they are skipped).

## Settled on 2026-12-22

- **R2-F18, searching without a named board:** confirmed. The live run read all 294 boards of the catalog.
- **CR1-6, the final review switch keeping its Submit permission:** obsolete. No command can click Submit.
- **F29, bullets close to the original facts:** now intended. An unsupported bullet is cut back or left out ([decision 20](decisions.md#20-remove-what-is-untrue-rewrite-once-then-skip)).

## Deferred (paused or frozen for v1)

Not worked on in v1, because the provider is paused or the feature is frozen. Kept so the facts are not lost.

| ID | Priority | Did | Expected | Actual | Status | Fix |
|---|---|---|---|---|---|---|
| W-3 | P3 | Web | Press Stop at the handoff, then Start | Approved documents are not asked about again | The same résumé and letter are shown for approval again | open | — |
| W-4 | P3 | Web | Read the progress list | Whole lines | The list scrolls and cuts its last visible line in half | fixed in code, live check pending | The list no longer scrolls inside a box, and each job shows once |
| W-5 | P2 | Web | Save the model key on the page | Chrome does not offer to store it | "Save password?" appears with the masked key, although the box is a masked text field (`f3c9d58` did not help) | open | — |
| F-1 | P1 | Writing | `load` a résumé with jobs that state no location | No location is stored or printed | The model answered "Remote" and the tailored résumé printed it beside the employer | fixed in code, live check pending | Every extracted value is checked against its own entry's lines |

## Steps the app does not take

A posting that needs an account is skipped. A video interview, a payment or an identity check on a form is yours to decide: the app leaves such fields empty and never confirms them.
