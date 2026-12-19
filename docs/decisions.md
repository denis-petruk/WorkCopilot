# Engineering Decisions

When you join an existing codebase, the most useful thing a senior developer can share isn't *what* the code does (you can read the code)—it's **why** it was built this way and what alternatives we explicitly rejected.

This document summarizes the key active product and architectural decisions behind `job_automation`.

---

## 1. Local Terminal App With 3 Pluggable LLM Providers

**Decision (December 17, 2026):** Support three working inference providers behind the single `LLMPort` / `LLMToolPort` boundary—**Ollama** (default, local), **NVIDIA Build**, and **Groq**—selectable via `LLM_PROVIDER` or `--provider ollama|nvidia|groq`. Keep the single-user terminal app, SQLite, PDFs, ranking, form controls, and private files local. No new web or desktop shell.

**Why:** Local Ollama (`qwen3.5:9b`) keeps data on localhost with zero API cost, while NVIDIA Build and Groq provide fast hosted chat-completions inference over `httpx` with zero extra SDK dependencies when local latency or token ceilings get in the way.

**Boundary:** Hard-PII scrubbing, the 3-level form field policy, OS Keychain / `SecretVault`, and manual submission gates are enforced in Python identically across all three providers. See [security](security.md#2-hard-pii-and-model-data).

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
- Generate the résumé summary, fact-cited bullets, and cover letter in one writer call (`tailoring-draft-v9`) with an expanded fact budget (`_FACTS_CAP = 9,000`) and a per-position fact floor, while Python renders contacts, employers, titles, verbatim date precision (year-only stays year-only), education, certifications, and languages from confirmed profile facts.
- Enforce a deterministic **Document Gate** between tailoring and the browser: hard flags (`letter_length` outside `170–400` words, for a letter of four paragraphs of about 70–90 words each; `commute_unconfirmed`, `gap_admission`, `project_attribution`, `date_mismatch`, `unsupported_employer`, `status_mismatch`, `ownership_mismatch`, `unsupported_summary`) get at most one automatic targeted revision (including exact word-count delta guidance) and otherwise park the posting before the browser opens. Soft flags warn the user without blocking.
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
