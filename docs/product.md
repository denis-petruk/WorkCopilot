# Product Overview

Welcome to `job_automation`. If you are joining the project for the first time, start here to understand **what the application does**, **why we built it with these specific constraints**, and **what it deliberately refuses to do**.

---

## What It Does

`job_automation` is a **local-first, single-user terminal application** that automates the repetitive parts of applying for jobs without giving up privacy, truthfulness, or human control.

From one command (`python -m job_automation`), a candidate can:

1. **Import and review a master résumé** (PDF, DOCX, TXT, or Markdown). Contact details and sensitive personal identifiers are scrubbed locally before the résumé text is sent to a local language model for structured extraction. The master file is preserved untouched as the baseline.
2. **Maintain a structured profile and skill catalog.** The candidate reviews extracted roles, projects, education, certifications, and country-scoped work authorizations. An industry-neutral skill catalog maps aliases and skill relationships (for example, `FastAPI` implies `Python`) without ever interrogating the user about skills they do not have.
3. **Search and filter real job postings.** The application searches boards through a process-isolated JobSpy runner, deduplicates postings by employer URL or requisition ID, filters out LinkedIn links and previously applied jobs, and shapes each job description before extraction.
4. **Match and rank deterministically.** Pure Python evaluates hard eligibility (country work authorization, sponsorship, security clearance, minimum years of experience) and required skill-group coverage, then ranks eligible postings so the strongest matches are tailored first.
5. **Tailor a grounded 1-page résumé and cover letter.** A local model drafts the summary, fact-cited bullets, and cover letter in one call using only confirmed evidence from the candidate's profile. Python renders all names, employers, titles, dates, education, and contacts, checks for unsupported claims, and auto-fits both documents into clean 1-page Letter PDFs.
6. **Fill application forms with human oversight.** A visible Chromium window (driven by Patchright) uploads the tailored PDFs, handles site logins and email verification codes through the OS Keychain and local mail adapters, pre-fills known fields in Python, uses a bounded tool loop for non-legal questions, pauses for any CAPTCHA, and stops at final review so the user decides whether to submit.
7. **Resolve parked applications and surface skill gaps.** If a posting pauses because a required fact or document check needs attention, the user can resolve it later without repeating search or extraction, and the end-of-run report highlights recurring skill gaps with up to three project and three certification suggestions.

---

## Why We Built It This Way

Automating job applications is high-stakes: the software speaks on behalf of a real person to real employers. Every major design choice flows from one rule: **save the candidate time, never misrepresent them, never leak their data, and never take an irreversible action they cannot see and overrule.**

### 1. Local Models by Default

A résumé, employment history, work-authorization status, and contact details are private data. Every model call runs against a local Ollama server behind a single `LLMPort` interface, one request at a time. Candidate data never leaves the machine to a third-party model API—the only outbound traffic is fetching job postings and submitting applications the user approves. Running locally also keeps token costs at zero and makes offline and live benchmarks reproducible against pinned model versions.

### 2. Python Decides; the Model Reads and Writes

Deterministic Python owns search filtering, deduplication, skill resolution, eligibility checks, ranking, document grounding, PDF rendering, Keychain secrets, CAPTCHA pauses, hard-PII blocking, and final submission. The local model is used where language understanding or prose matters: extracting structure from text, drafting tailored summaries and letters, and navigating dynamic form/login pages within strict tool and call limits.

Because every business rule lives in pure Python, you can test it in milliseconds, trace why a posting was skipped, and reproduce every decision deterministically.

### 3. Truthful Tailoring, Zero Fabrication

Tailoring means selecting and phrasing real experience for a specific role—never inventing credentials, tools, metrics, or work history. Python injects employers, titles, dates, education, and contact information directly from confirmed profile records. Every résumé bullet must cite a real fact from that position, and a deterministic document gate flags or drops claims the profile does not support before the browser ever opens.

### 4. Built Around Context Engineering and LangGraph

Small local models (7B–9B parameters) degrade quickly when flooded with raw HTML or boilerplate. Treating the context window as a strict budget is a core engineering pillar of this project:

- Job descriptions are deterministically split into labeled sections (dropping benefits and EEO boilerplate) before extraction.
- Prompts enforce explicit character caps, output token budgets, and structured JSON schemas instead of free-form prose parsing.
- Oversized input fails fast (`LLMContextOverflow`) instead of being silently truncated.
- LangGraph manages the multi-step `run` workflow with durable SQLite checkpoints so a user can pause at a CAPTCHA, document review, or `Ctrl-C` and resume later without repeating model calls.

### 5. Responsible AI in Practice

Rather than treating AI safety as abstract principles, each Responsible AI dimension maps to concrete code in this repository:

| Principle | Concrete control in `job_automation` |
| --- | --- |
| **Fairness** | Every posting is scored by the same deterministic rules. The tool never stuffs unowned keywords into a résumé, and legal/EEO/consent fields never reach a model. |
| **Explainability** | Every skip, park, or match records an explicit reason code alongside per-posting artifacts (`job.json`, `match.json`, `report.json`). |
| **Privacy & Security** | Local Ollama inference; contact details and hard PII are scrubbed before any prompt; passwords live solely in the OS Keychain; JSONL traces log metadata only; tests use synthetic data only. |
| **Safety** | Third-party text (job descriptions, DOM, résumés, emails) is fenced as untrusted data. CAPTCHAs pause for a human and are never solved automatically. |
| **Controllability** | Document review and final submission review are enabled by default, revisions are capped, `--no-submit` provides a safe dry-run mode, and per-run tailoring caps (`RUN_MAX_POSTINGS`, default 3, max 5) keep runs bounded. |
| **Veracity** | Fact-cited bullets, deterministic grounding checks, schema validation, and held-out benchmark datasets kept separate from tuning cases. |
| **Transparency** | Every prompt version is registered in [prompts.md](./prompts.md), open limitations are documented honestly in [known-issues.md](./known-issues.md), and users can inspect every tailored PDF before upload. |

---

## Candidate Lifecycle at a Glance

```mermaid
flowchart LR
    A["Master Résumé<br/>(PDF / DOCX / TXT / MD)"] --> B["Local PII Scrub &<br/>Structured Extraction"]
    B --> C["User Review &<br/>Confirmed Profile"]
    C --> D["Job Search &<br/>Deduplication"]
    D --> E["Deterministic Match<br/>& W3 Ranking"]
    E --> F["1-Page Grounded<br/>Résumé & Letter PDF"]
    F --> G["Human Document Review<br/>& Browser Form Fill"]
    G --> H["Final User Review<br/>& Submission Gate"]
    H --> I["Outcome Ledger &<br/>Gap Recommendations"]
```

### How Candidate Data Evolves

- **Master résumé is immutable:** Tailored PDFs are written per job into private output folders; the original master résumé is never overwritten.
- **Safe re-imports:** Loading an updated master résumé merges by stable identities and optimistic locking (`revision`), preserving manually confirmed answers (such as country work authorizations or pronouns) instead of wiping them out.
- **Explicit confirmation:** Profile data is reviewed and confirmed before runs proceed. Search-time preferences (such as target job title or location) are stored separately from confirmed legal application answers—searching in Canada never implies legal work authorization in Canada.
- **No missing-skill interrogation:** If a job asks for a skill not in the candidate's profile, the matcher records a gap rather than interrupting the user to ask whether they secretly know it.

---

## Deliberate Non-Goals

Knowing what we *don't* build keeps the codebase small and reliable:

- **No cloud backend or multi-user accounts:** Built for one local user on their own machine.
- **No web server or desktop Electron shell:** Everything runs cleanly from the terminal app (`python -m job_automation`).
- **No LinkedIn scraping or auto-applying:** LinkedIn is excluded as both a search source and an application destination (including redirects).
- **No automated CAPTCHA solving or secondary-2FA bypassing:** CAPTCHAs pause for the human; authenticator/SMS MFA and SSO-only portals skip safely.
- **No silent auto-submission:** Final submission review defaults to on; automatic submission only runs when the user explicitly disables final review, and turning review back on revokes it immediately.
