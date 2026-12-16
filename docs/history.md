# Project History

A concise chronological record of **major product decisions and outcomes**—what changed, why we made the call, and what it unlocked. For code-level release notes, see [CHANGELOG.md](../CHANGELOG.md).

---

## 2026-12-16 — Five branches merged and résumé extraction reviewed

PR #58 brought together search and ranking cleanup, résumé parsing, date handling and PDF layout, run reporting and form progress checks, and benchmark trends. Search now counts duplicate occurrences separately from final outcomes. A stalled form records why it stopped.

We kept `resume-extraction-v12` as the default. The two strongest eligible alternatives each produced three clean results in five live trials, below the 90% target. Both hit the output limit on every trial. Recorded replay still passes, so we track live reliability and latency separately. The experimental settings remain outside the release.

The Greenhouse checks now share one held-out run for route accuracy, field accuracy and both combobox counts. Each assertion still fails independently when its metric changes.

## 2026-12-15 — ATS Classification, Year-Only Experience Calibration & JD Extraction Hardening (`job-model-extract-v8`)
- **Decision:** Classify Greenhouse short-links (`grnh.se`) and eight live ATS hosts cleanly, replace pessimistic lower bounds on year-only résumé timelines with midpoint-length substitutes in `total_experience_months`, and harden JD extraction (`job-model-extract-v8`) with deterministic metadata-footer stripping, verbatim skill recall, posting-country fallback, and sponsorship denial verification (`"unknown"` unless explicitly denied).
- **Outcome:** Offline tests reached `1,590` passing across `7/7` passing benchmark suites (`02-match` 0.8132, `16-extraction` 1.0, `11-pipeline` 1.0), eliminating unverified `sponsorship: "not_offered"` skips and year-only `hard_years` false skips at zero extra LLM calls.

## 2026-12-15 — Live End-to-End Audit & Documentation Overhaul
- **Decision:** Run a full clean-database live walkthrough from résumé PDF import through search, matching, tailoring, and browser form opening, then split repository docs cleanly for human developers and external readers.
- **Outcome:** Confirmed in live runs that zero secrets or personal data leak into JSONL traces, `MODEL_FORM` preflight catches missing configuration before search, `--no-submit` makes zero clicks, and browser errors exit cleanly. Identified a clear upstream-to-downstream cascade of live quality issues (intake token budgeting, planned-skill filtering, `grnh.se` classification, year-only experience bounds, PDF date/layout polish, and external-ATS cookie overlays) now tracked in [known-issues.md](./known-issues.md) and [project-status.md](./project-status.md).

## 2026-12-14 — Hybrid Auth & Form Automation + Whole-Page Form Intelligence
- **Decision:** Keep deterministic Python in charge of matching, tailoring, Keychain secrets, hard PII, legal fields, CAPTCHAs, and final submission, while introducing a **bounded LangGraph tool loop** exclusively for multi-step site logins, MCP/IMAP email verification codes, and unresolved non-legal form questions.
- **Outcome:** Added stable per-document form IDs, `aria-labelledby` label resolution, `react-select` combobox probing, single-call whole-page form answering (`form-answers-v3`), deterministic profile resolvers, `--form-site` filtering, `--no-submit` dry runs, visible-only auth classification, opaque `SecretVault` credential/OTP handles, and `FallbackMailPort` (MCP mail with IMAP fallback). Offline tests grew to `1,564` passing across `7/7` passing benchmark suites.

## 2026-12-13 — Grounded Tailoring, Group Matching & Document Quality Gate
- **Decision:** Fix matching and tailoring gaps discovered in the first live audit by moving to group-based matching (`any_of` alternatives + W3 ranking), verbatim-evidence JD extraction (`job-model-extract-v7`), relevance-scored tailoring briefs (`tailoring-draft-v4`), an expanded skill-alias catalog, and a deterministic Document Gate between tailoring and the browser.
- **Outcome:** Eliminated flat-list penalties on alternative skill requirements, prevented stale cached drafts from hiding renderer changes (`RESUME_RENDERER_VERSION`), caught unsupported claims/attributions before any browser opens, and pinned benchmark quality gates (`rank_accuracy = 1.0`, `bullets_kept = 1.0`, `unsupported_claim_rate = 0.0`).

## 2026-12-12 — LangGraph Run Orchestration, Patchright & Terminal-First Focus
- **Decision:**
  1. Adopt **LangGraph** for the full `run` pipeline (`run_graph.py` with `SqliteSaver` checkpoints and native human interrupts) and adopt LangChain/LangGraph building blocks incrementally over hand-rolled glue.
  2. Replace Playwright with **Patchright** driving installed Google Chrome so anti-bot fingerprinting no longer blocks users from manually solving CAPTCHAs.
  3. Drop the planned FastAPI server and Electron desktop shell to stay focused on one fast, reliable terminal application.
- **Outcome:** Users can pause mid-run (`Ctrl-C`, CAPTCHA, document review, final review) and resume via `run --resume` with zero repeated search, extraction, or writer calls. Append-only `posting_outcomes` and `submit_attempts` replaced permanent blind skips with version-stamped re-evaluation and idempotent submit protection.

## 2026-12-10 – 2026-12-11 — Bounded Pipeline, Single-Screen Terminal App & Benchmarks
- **Decision:** Redesign discovery and execution into a bounded, one-posting-at-a-time pipeline with deterministic JD chunking, JD-hash caching, 1-page ReportLab PDF auto-fitting, user-only JSONL LLM tracing, and offline benchmarks with `pandas`-drawn SVG charts.
- **Outcome:** Delivered the unified `python -m job_automation` interactive terminal app and one-step CLI (`load`, `profile`, `gaps`, `run`, `traces`, `bench`, `reset`), cutting per-posting LLM overhead via deterministic pre-screening and caching while giving every pipeline stage measurable offline regression charts.

## 2026-12-06 – 2026-12-09 — Candidate Domain, Skill Graph, Search, Forms & Resolution Core
- **Decision:** Build the core hexagonal bounded contexts cleanly from the inside out: privacy-scrubbed résumé intake (`Candidate` v3 with optimistic locking), a cycle-free industry-neutral skill catalog and pure experience resolver, process-isolated JobSpy search with `OD-25` deduplication, Keychain-backed form automation with mandatory final review, and end-of-run parked-application resolution.
- **Outcome:** Established strict offline testability (`tests/architecture/test_import_boundaries.py`), zero-cloud local Ollama inference behind `SerializedLLMPort`, and full end-to-end synthetic coverage before opening live browser runs.

## 2026-12-01 — Foundation & Safety Boundaries
- **Decision:** Establish non-negotiable safety invariants from day one: local-only inference, hard-PII exclusion before any LLM prompt, fail-closed human submission gate, CAPTCHA human pause (never automated bypass), LinkedIn exclusion, and strict offline synthetic testing.
- **Outcome:** Created the architectural and security foundation that kept privacy and submission safety green across every subsequent milestone and live audit.
