# Project Status

> **Last updated:** 2026-12-16
> **Offline health:** Green — `1,724` offline tests passing (`15` skipped), `7/7` benchmark suites PASS, `ruff` and strict `mypy` clean.
> **Live end-to-end health:** Safety controls, intake budget/CLI ergonomics, ATS classification, JD verification, and years-matching midpoint are verified live; remaining intake truthfulness/compact extraction, search paging, tailoring/PDF layout, and external-ATS form navigation fixes are merged offline and awaiting live end-to-end verification.

---

## What Works vs. What Needs Fixing

| Area | Offline Suite | Live End-to-End Status |
| --- | --- | --- |
| **Privacy, Safety & Preflight** | Passing (`0` secret leaks, `0` legal overrides) | **Verified working** — JSONL traces emit zero secrets/PII, `MODEL_FORM` preflight stops misconfigured runs before search, `--no-submit` executes zero clicks, and browser failures exit cleanly into `report.json`. |
| **1 · Résumé Intake (`load`)** | Passing (`16-extraction` 1.0 + intake suite) | **Budget & CLI verified live; truthfulness & compact extraction merged offline** — Default token estimation (`3.5` chars/token), trace error codes/tokens, code-only `load` errors, and `city`/`region` editing are verified live. Planned-skill exclusion, PDF bullet/category parsing, `Technologies:`/credential/location/issuer/`Status:`/Leadership extraction, and compact `resume-extraction-v12` are merged offline and awaiting live master-CV A/B verification. |
| **2 · Search & Matching (`run`)** | Passing (`02-match` 0.8132, `11-pipeline` 1.0, `16-extraction` 1.0) | **ATS, JD & years verified live; paging & counts merged offline** — `grnh.se` (`greenhouse`) and 8 ATS hosts (`ats`), year-only midpoint (`matcher-v3`) with numeric `hard_years` detail, and `job-model-extract-v8` (`verify_sponsorship`, `verbatim_keyword_recall`, `inherit_country`) are verified live. Multi-page search continuation and `counts.duplicates` are merged offline and awaiting live verification. |
| **3 · Tailoring & PDF Output** | Passing (`03-tailor` 1.0, `tailoring-draft-v5`) | **Merged offline, live check pending** — Year-only dates render as written; the writer brief (`_FACTS_CAP = 9,000`) keeps at least two facts per role; cover letters of 170–320 words pass while blocking unconfirmed commute claims; the PDF has no raw `**`, no dangling `·`, a styled Education section, and Certifications. |
| **4 · Browser Forms & Reports** | Passing (`04-forms` 1.0, `07-run` 1.0) | **Merged offline, live check pending** — Common cookie banners get a bounded dismissal attempt, bare `"Save"` is excluded from next-page navigation, two unchanged form steps park cleanly, and traces/reports carry timestamps, structural reasons, and deduplicated parked counts. |

---

## Why We Fix Upstream First

Live testing showed that errors cascade down the pipeline: a noisy or inaccurate résumé profile corrupts matching, tailoring, and form filling downstream, while site-filter and years-matching issues starve live form testing of real postings.

```mermaid
flowchart LR
    I["1. Intake Parsing & Budget"] --> M["2. Search, JD Extract & Matching"]
    M --> T["3. Tailoring Brief & PDF Layout"]
    T --> F["4. Browser Forms & Reports"]
```

---

## Immediate Roadmap

All open items are tracked cleanly in [known-issues.md](./known-issues.md). The five quality-recovery milestones are now implemented and merged offline, with the first and third partially verified live:

1. **Intake reliability & CLI ergonomics (verified live):** Token estimation (`3.5` chars/token), failed-call error codes and token counts in traces, code-only `load` errors, and `region`/`city` prompts in `profile` and `gaps`.
2. **Intake truthfulness & PDF parsing (merged offline; live master-CV A/B pending):** Planned/study exclusion from confirmed skills, PDF bullet/category cleanup, project `Technologies:` extraction, credential/location/issuer/`Status:`/Leadership retention, and compact `resume-extraction-v12` (with live reliability A/B verification; section-split extraction remains benchmark-only).
3. **Search ATS coverage, JD verification, years matching & paging (ATS/JD/years verified live; paging & counts merged offline):** Verify multi-page continuation and duplicate counts against real postings.
4. **Tailoring grounding & PDF polish (merged offline; live check pending):** Verify year-only date precision, expanded brief fact budget (`_FACTS_CAP = 9,000`), `170–320` word cover letters with commute-claim blocking, and PDF layout for headers, Projects, Education, and Certifications.
5. **Form cookie handling, progress guard & reporting (merged offline; live check pending):** Verify cookie dismissal, two-step progress checks, timestamped non-PII form traces, and deduplicated report reasons on external portals.

The next milestone runs the combined live verification sweep (`bench all --live`, extraction reliability A/B, and full `--no-submit` runs on Greenhouse and external portals including multi-step login and MCP/IMAP email verification), followed by benchmark-relevance updates and deferred `BlockerPolicy` automation (video interview, payment, and identity-verification skips).
