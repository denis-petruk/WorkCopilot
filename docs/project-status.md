# Project Status

> **Last updated:** 2026-12-15
> **Offline health:** Green — `1,564` offline tests passing, `7/7` benchmark suites PASS, `ruff` and strict `mypy` clean.
> **Live end-to-end health:** Safety controls pass live; intake, search/matching, tailoring/PDF layout, and external-ATS form navigation have active bugs currently being fixed in upstream-to-downstream order.

---

## What Works vs. What Needs Fixing

| Area | Offline Suite | Live End-to-End Status |
| --- | --- | --- |
| **Privacy, Safety & Preflight** | Passing (`0` secret leaks, `0` legal overrides) | **Verified working** — JSONL traces emit zero secrets/PII, `MODEL_FORM` preflight stops misconfigured runs before search, `--no-submit` executes zero clicks, and browser failures exit cleanly into `report.json`. |
| **1 · Résumé Intake (`load`)** | Passing on synthetic fixtures | **Needs fixes** — Default prompt token estimation is overly conservative and can truncate long 3–4 page PDFs; extraction promotes "planned/unverified" study lines into confirmed skills, drops some skill categories/sections, and misses `region` editing in `profile`/`gaps`. |
| **2 · Search & Matching (`run`)** | Passing (`02-match`, `16-extraction`) | **Needs fixes** — `SITE_SUFFIXES` misses Greenhouse short-links (`grnh.se`) and several live ATS hosts; multi-posting runs stop after 1 JobSpy page when page 1 finds a single match; year-only résumé spans collapse to a pessimistic lower bound (`1.2 yrs`) that over-skips on `hard_years`; JD extraction occasionally hallucinates `sponsorship: "not_offered"` or drops skills. |
| **3 · Tailoring & PDF Output** | Passing (`03-tailor`) | **Needs fixes** — Year-only employment dates render with a fabricated `"Jan"` prefix; the writer fact cap drops too many facts on detailed profiles; concise ~200-word cover letters park on the `230–320` word floor; PDF rendering shows raw `**` on Projects and needs cleaner Education/Certifications layout. |
| **4 · Browser Forms & Reports** | Passing (`04-forms`, `07-run`) | **Needs fixes on external ATS / awaiting live Greenhouse pass** — Cookie banners can block form fields while the `"Save"` button matcher loops without a stuck-page guard; form traces omit timestamps/workflow metadata and form-parked postings lose their reason string in `report.json`. |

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

All open items are tracked cleanly in [known-issues.md](./known-issues.md). Fixes are sequenced in five focused milestones:

1. **Intake reliability & CLI ergonomics:** Calibrate token estimation so multi-page résumés load cleanly with default settings, preserve failed-call error codes and token counts in traces, handle `load` errors without tracebacks, and add `region`/`city` prompts to `profile` and `gaps`.
2. **Intake truthfulness & PDF parsing:** Keep planned/study items out of confirmed skills, strip PDF bullet control chars and wrapped-line fragments, parse skill categories and project tech stacks accurately, and retain education credentials, role locations, issuers, status caveats, and leadership sections.
3. **Search ATS coverage, paging, JD verification & years matching:** Recognize `grnh.se` and major live ATS hosts, page across JobSpy batches until the run target is filled, calibrate year-only experience bounds, and deterministically post-verify extracted `sponsorship` claims against the JD text.
4. **Tailoring grounding & PDF polish:** Preserve year-only date precision, expand the writer fact budget with per-position floors, relax the cover-letter word floor while blocking unconfirmed commute claims, and clean up PDF typography for headers, Projects, Education, and Certifications.
5. **Form cookie handling, progress guard & reporting:** Dismiss blocking cookie overlays, narrow next-button matching away from bare `"Save"`, add a 2-step stuck-page guard, and record full timestamps, park reasons, and deduplicated counts in traces and `report.json`.

Once those five milestones land, the next live milestone verifies full end-to-end `--no-submit` runs on Greenhouse and external portals (including multi-step login and MCP/IMAP email verification), followed by deferred `BlockerPolicy` automation (video interview, payment, and identity-verification skips).
