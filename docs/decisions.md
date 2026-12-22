# Engineering Decisions

When you join an existing codebase, the most useful thing a senior developer can share isn't *what* the code does (you can read the code)—it's **why** it was built this way and what alternatives we explicitly rejected.

This document summarizes the key active product and architectural decisions behind `job_automation`.

---

## 1. Local Terminal App, NVIDIA Build Only for v1

**Decision (December 19, 2026, replaces the three-provider decision of December 17):** v1 runs on **NVIDIA Build** only, over the `httpx` chat-completions adapter behind `LLMPort` / `LLMToolPort`. **Ollama** and **Groq** are paused: their adapters stay in the code, frozen and not expanded, and return after v1. Until ticket 45a changes the code default, `LLM_PROVIDER` still defaults to `ollama`, so v1 runs set `LLM_PROVIDER=nvidia`. The single-user terminal app, SQLite, PDFs, ranking, form controls and private files stay local. No web or desktop shell.

**Why:** Groq's free tier allows 8,000 tokens per minute, and one multi-page `load` needs more than that, so it fails with HTTP 429. Local `qwen3.5:9b` is slow on this machine and drops the education and credential sections on `load`. Tuning prompts, budgets and acceptance numbers on three providers tripled the live checks without improving any one of them. NVIDIA passed every live check so far (`load` in 4 calls, documents within 4 calls per posting, forms through `NO_SUBMIT`).

**Trade-off:** with NVIDIA, the scrubbed résumé, job descriptions and form questions leave the machine (see [security](security.md#2-hard-pii-and-model-data)). Hard-PII scrubbing, the field policy and `SubmissionGate` are enforced in Python whatever the provider.

**Rejected alternatives:** keeping Ollama as the default (too slow, incomplete profiles); dropping the paused adapters (they are the path back to a fully local run after v1).

---

## 2. Hexagonal Architecture Without Frameworks

**Decision:** Organize the codebase into pure domain packages (`candidate`, `skills`, `jobs`, `tailoring`, `forms`, `resolve`), narrow `Protocol` ports, concrete adapters under `infrastructure/`, and one explicit composition root (`entrypoints/bootstrap.py`). No ORM, no DI framework, no generic `BaseRepository`.

**Why:** Keeping SQL, HTTP, LangChain, Patchright, and LangGraph completely out of `domain/` makes business rules trivial to unit-test and reason about. Explicit constructor injection in `bootstrap.py` lets you see the entire object graph in one file without hidden container magic.

**Rejected alternatives:** SQLAlchemy ORM (hides transaction boundaries and WAL/CAS semantics); global singletons or service locators (make offline testing and isolation fragile).

---

## 3. Deterministic Python Core + Bounded Hybrid Tool Loop for Auth & Forms

**Decision:** Deterministic Python owns search filtering, deduplication, matching, ranking, tailoring grounding, the document gate, the run graph, OS Keychain credentials, `SubmissionGate`, CAPTCHA pauses, hard PII, and legal/EEO fields. Bounded LangGraph tool calling (`form-tool-v1`, 11 allowlisted tools, capped at 8 LLM calls / 12 tool steps / 3 empty repeats) is permitted *only* inside Auth + Form handling.

**Why:** Early attempts at purely static form rules could not keep up with multi-step ATS login flows (`email → password → verification code`) and diverse open-ended screening questions. At the same time, giving a model unrestricted control over the entire pipeline breaks reproducibility and safety. Scoping tool calling strictly to Auth + Form—while keeping zero submit tools and enforcing legal/PII rules in Python—gives us the reliability of code where stakes are highest and the adaptability of a model where web layouts vary.

**Rejected alternatives:** Unbounded autonomous agent loops across the whole pipeline (unpredictable, high token cost, unsafe); rigid regex-only form handling (parks too many fillable applications).

---

## 4. LangGraph for Durable `run` Orchestration—and No Checkpointer for Forms

**Decision:** Adopt LangChain/LangGraph primitives incrementally where they beat hand-written glue (`ChatOllama` for local Ollama, plain `httpx` chat-completions adapters for NVIDIA and Groq, plus `StateGraph` and `ToolNode` for orchestration). Specifically:
- `orchestration/run_graph.py` runs the full `run` pipeline as one LangGraph state graph with native `interrupt` points (CAPTCHA, document review, final review, resolve) and a `SqliteSaver` checkpointer in private `run-state.db`.
- `orchestration/form_graph.py` (`LangGraphFormToolLoop`) compiles **without** a checkpointer.

**Why:** A plain Python `for` loop handles human pauses, `Ctrl-C`, and mid-run crash recovery poorly. `SqliteSaver` lets `run --resume` pick up cleanly with zero repeated search, extraction, or writer calls. Conversely, the ephemeral form tool loop never writes checkpoints so transient DOM messages or tool transcripts can never persist to disk.

**Rejected alternatives:** Hand-rolled resume state machine inside `pipeline.py` (brittle); persisting form tool-loop messages to SQLite (unnecessary data retention risk).

---

## 5. Patchright Over Playwright for Browser Automation

**Decision:** Use Patchright (a drop-in Chromium driver fork) driving the locally installed Google Chrome channel with a persistent user profile for all browser adapters.

**Why:** A visible browser lets a person inspect form state and handle any manual verification. If a site denies access, stop; do not switch drivers to get around a restriction.

---

## 6. Structured JD Chunking, Verbatim Grounding & JD-Hash Caching

**Decision:** Deterministically split job descriptions into labeled sections (`chunk_jd`, stripping Workday/ATS metadata footers) before calling `job-model-extract-v9` once per unique posting, verify model-returned lines verbatim against the source text, run deterministic post-verification (`verify_sponsorship` resetting unverified `not_offered` to `"unknown"`, `verbatim_keyword_recall`, and `inherit_country` posting-country fallback), and cache results in `job_model_cache` keyed by `(jd_sha256, prompt_version)`.

**Why:** Sending raw 15 KB job postings to a model wastes context tokens on company boilerplate and degrades skill recall. Verbatim line verification prevents hallucinated requirements from entering matching, and hashing the JD + prompt version means re-runs cost zero extraction calls while automatically invalidating the cache whenever the prompt changes.

**Rejected alternatives:** Passing raw HTML/text directly to a model (high overflow and hallucination rate); multi-pass LLM extraction per section (multiplies latency and call count).

**Posting text is data (`job-model-extract-v10`):** lines addressed to a model are cut before chunking, a country counts only when a location or eligibility line names it, and sponsorship follows the posting's own wording. The line filter is pattern matching, so a rephrased instruction can pass it; the source-line checks and the gate still apply.

---

## 7. Group-Based Matching & W3 Ranking

**Decision:**
- Treat each requirement group (including `"A, B, or C"` `any_of` alternatives) as one unit; aliases and `implies` relations in the skill catalog count as owned, while `related_to` skills stay missing.
- Check hard gates (country authorization, sponsorship `not_offered` vs `requires_sponsorship`, clearance, strict overall minimum years with degree-or-years alternatives and midpoint length calibration on year-only résumé spans) before scoring required-group coverage (60% floor).
- Rank passing postings on each batch page using **W3** (`RANK_SCHEME` in `jobs/domain/policies.py`): required-group coverage → preferred coverage → count of met required groups → original batch order.
- Record explicit `matched`, `missing`, `years`, and `degree` fields on every `match.json` result (removing the old ambiguous `unchecked` bucket).

**Why:** Earlier flat skill lists penalized candidates for lacking two out of three alternatives in an `"or"` group, and a 2:1 weighted required/preferred formula (W1) scored only `0.6` on benchmark ranking splits versus `1.0` for W3. Explicit `matched` and `missing` lists make every score explainable to the user.

**Rejected alternatives:** 2:1 required/preferred weighted scoring (W1, worse ranking accuracy); fuzzy string similarity without a catalog DAG (false matches across unrelated tools).

---

## 8. Fact-Cited Tailoring, Document Gate & Deterministic 1-Page PDFs

**Decision:**
- Generate the résumé summary, fact-cited bullets, and cover letter in one writer call (`tailoring-draft-v10`) with an expanded fact budget (`_FACTS_CAP = 9,000`) and a per-position fact floor, while Python renders contacts, employers, titles, verbatim date precision (year-only stays year-only), education, certifications, and languages from confirmed profile facts.
- Code repairs the draft before the gate reads it (`tailoring/domain/repair.py`): it writes the letter's opening and closing lines, keeps each sentence and fact once, drops sentences any gate rule rejects and all visa or work-authorization statements, cuts trailing outcomes the facts do not state, and, only for a real but short letter, adds unused confirmed highlights, projects, skills and completed education. A résumé bullet that fails grounding is replaced by the confirmed fact. The floor is 90 words because that is an opening, a few concrete sentences and a close; 170 made a one-role profile pad and repeat.
- Enforce a deterministic **Document Gate** between tailoring and the browser: hard flags (`letter_length` outside `90–400` words; `commute_unconfirmed`, `gap_admission`, `project_attribution`, `date_mismatch`, `unsupported_employer`, `status_mismatch`, `ownership_mismatch`, `unsupported_summary`) get at most one automatic targeted revision (including exact word-count delta guidance) and otherwise park the posting before the browser opens. Soft flags warn the user without blocking.
- Auto-fit résumés to one Letter page deterministically in `pdf_writer.py` (gentle font scaling down to 9 pt, then dropping lowest-ranked bullets by tier, with clean inline bold handling, two-column Education/Certifications rows, and non-dangling header separators) and stamp `RESUME_RENDERER_VERSION` into the draft cache digest.

**Why:** Separating prose generation from factual layout guarantees the model can never corrupt dates, employer names, or contact info. Stamping the renderer version into the cache key ensures formatting fixes immediately regenerate stale drafts without needing a prompt bump.

**Rejected alternatives:** Letting the LLM output full Markdown/HTML résumés (layout drift and hallucinated headers); silently uploading flagged documents without a gate.

---

## 9. Safety-First Forms: Opaque `SecretVault`, 3-Level Field Matrix & `SubmissionGate`

**Decision:**
- Store generated site passwords and IMAP secrets exclusively in the OS Keychain under one `job-automation` service; never write secrets into SQLite, JSON, checkpoints, prompts, or traces.
- Inside the Auth + Form tool loop, passwords and email OTPs live behind ephemeral in-memory handles (`cred_N`, `otp_N`) inside `SecretVault`, with OTP handles purged immediately after entry and `SecretVault.redact()` scrubbing any browser/tool error.
- Fetch email verification and login codes via `FallbackMailPort` (MCP mail primary, IMAP fallback) with strict sender-domain matching and Python-only code extraction (zero raw email HTML in LLM context). Skip secondary 2FA/SMS and SSO-only portals fail-closed.
- Enforce the **3-level field matrix** in code: legal + hard PII are Python-only (`0` LLM overrides); non-legal open writing goes to `FormOpenWriter` at writer temperature with redacted résumé context; non-legal closed screening picks a verified DOM option at temperature `0.0`. Models answer only empty required non-legal fields; person names and links come from the confirmed profile only.
- **Home-country work authorization on `load` (December 18, 2026):** the résumé address's home country is recorded as authorized with no sponsorship required, deterministically and with `0` LLM calls; other countries are never inferred, an unresolvable country records nothing, and a `profile` answer always wins. Without it every Greenhouse form parked on the required authorization question; the user still reviews every answer before Submit.
- Keep `SubmissionGate` and `SubmitLedger` strictly in Python with zero submit tools exposed to any model.

**Why:** Prompt instructions alone can drift or be manipulated by hostile web pages. Enforcing secret isolation, legal-field refusals, and final submit authorization in deterministic Python ensures safety holds even if a local model makes a bad tool call.

---

## 10. Append-Only Outcomes & Version-Stamped Re-Evaluation

**Decision:** Record posting outcomes in append-only `posting_outcomes` (`applied`, `parked`, `failed`, `skipped`) alongside `submit_attempts` (idempotency reservation before any click), stamping skips with the current extractor, matcher, skill-catalog, and profile versions.

**Why:** Early runs stored permanent skips in `pipeline_postings`, which meant fixing a matcher or catalog bug never re-evaluated previously skipped jobs. Version-stamped skips automatically re-check postings whenever your profile, skill catalog, matcher, or extractor improves, while terminal `applied` records remain permanently protected against duplicate applications.

---

## 11. Verify upstream facts before downstream output

**Decision:** Check the imported profile against a known source before evaluating job matching, documents or forms.

**Why:** A duplicate role can change eligibility and produce an inaccurate résumé even when each later stage behaves as designed.

---

## 12. Separate contract tests from live evidence

**Decision:** Retire the seven synthetic replay suites, generated charts and CSV trend reports. Keep small, deterministic tests for safety, storage, domain contracts and reproduced regressions, and evaluate intake, matching, tailoring, and forms separately on live runs.

**Why:** Replaying a valid response could produce a perfect score while the local model hit its completion limit on the real task. Record the model settings, elapsed time, actual output checks and limitations. A captured page is useful for repeatability but cannot confirm a live site works.

---

## 13. Sectioned `load` budget and leadership entries as projects

**Decision:** `load` makes at most five model calls per résumé, retries included: one per section, plus one retry of the experience section at half the output cap. Entries under a leadership or community heading are stored as projects, never as roles. Their organization, location and date range go into the project description, because projects carry no date fields. A project named inside a leadership entry, or returned by two section calls, is stored once.

**Why:** A volunteer or leadership entry recorded as a role changes eligibility and tailoring. A duplicated or split row then flows into ranking, documents and form answers. Four calls is one per section (profile, skills, experience, projects); retries count against it, so a slow or failing section falls back to deterministic recovery instead of adding calls. Each provider is compared on the same counts: roles, projects, education, credentials, duplicate rows, calls and cap hits.

---

## 14. v1 Is an Autonomous Greenhouse Loop With Submit Chosen per Run

**Decision (December 19, 2026):** v1 is one command, `python -m job_automation`, that runs until every matching Greenhouse posting has been handled. It stops only for an answer it does not have and, in manual Submit mode, for the user's Submit click; in auto mode it clicks Submit itself once per completely filled form. The choices behind it, each picked for the most automation without giving up a safety rule:

| Question | Decision | Rejected |
| --- | --- | --- |
| Which boards | A catalog of public Greenhouse board slugs in SQLite, seeded in the repo (a community list only if its license allows redistribution, else a curated seed plus a local import); a board that answers 404 is disabled automatically | Search-engine discovery of slugs (fragile, terms-of-service risk); the 5-board limit |
| What to search | A search plan built from the confirmed profile with 0 model calls: role families from all positions and skill clusters, a seniority band from resolved years, home-country scopes, excluded functions; shown once and confirmed | A typed title; one model call for title synonyms |
| Region-wide remote | "Remote – North America", "Americas", "Global", "Anywhere" count as open to a Canadian profile; the job description's country and sponsorship facts still decide eligibility | Only "Remote" plus the exact country name, which dropped onsite and hybrid postings and returned 0 results on about 10 live runs |
| Model-call caps | 25 extractions and 3 forms per cycle; the loop keeps running cycles; a provider 429 or outage pauses with backoff instead of failing postings | Caps that end the run |
| Document review | No approval step. A hard Document Gate flag gets one automatic revision; if it survives, the master résumé PDF is sent without a cover letter (it is the candidate's own document); the posting is parked only when the form requires a letter | Prompting for every draft; parking every flagged posting |
| Unfillable field | The Chrome tab is handed to the user with the list of unfilled fields; the user fills them and submits, or presses `s` to skip | Parking the posting |
| Repeated questions | Three answer levels: legal facts in the profile, reusable answers (notice period, relocation, links, EEO choice) shared by all companies, company-specific answers | Every answer scoped to one employer |
| Unknown sponsorship | Asked inline once per country and saved; the posting is parked only while it stays unanswered | Answering "Yes" or "No" by default (a legal fact must not be guessed) |
| After the user's Submit | Watch read-only for the confirmation page or text, record `applied`, open the next posting; `a`/`s`/`p` keys when unclear; a closed tab is never treated as applied | One keypress after every form |
| Nothing left | Print a summary and exit | Polling the boards forever |
| Submit | One question at the start of each run: manual (the user clicks, the default) or auto (Python clicks once per completely filled form through `SubmissionGate`). No model gets a submit tool. Decided December 19, 2026: auto-submit is kept as a mode, not removed | A model-driven click; a hidden stored setting; removing auto-submit |
| Concurrency | One posting at a time; background preparation of the next posting is deferred | Prefetch in the first version |

**Why:** the pipeline after search already works on NVIDIA; the losses were at the front (5 boards, a typed title, a location filter that dropped most postings) and in the human stops (approval of every draft, a crash when the user pressed Submit). A long loop runs as an outer supervisor of small graph cycles, so run state, checkpoints and memory stay bounded.

---

## 15. Live Evaluation Instead of Replay Suites; One App Without Legacy Paths

**Decision (December 19, 2026):** agent and prompt quality is measured on live NVIDIA runs (planned ticket 45j: intake, matching, tailoring and form metrics, prompt A/B, and a leak scan of the run diary before anything is committed). After the loop works, the legacy search (JobSpy, Indeed) and the commands that fed it are removed, every setting comes from the environment, and no helper, module or test stays without a use (45k, 45l). Paused features (Ollama, Groq, other sites, custom MCP mail, sign-in and registration) stay frozen in the code for later.

**Why:** see decision 12; a smaller codebase with one entry point is easier to check, explain and keep safe.
