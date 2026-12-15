# Sources, Evidence, and Limitations

> **Scope / Area:** Source inventory, offline verification evidence, and live claim boundaries across the terminal pipeline (Stages 01–36b)
> **Product Stage:** Terminal pipeline implemented end to end (Stages 01–36b); live Run-3 gaps tracked in [project-status.md](./project-status.md).
> **Claim Status:** `implemented/exists` and offline-verified (`1,564` tests, `7/7` benchmark suites PASS) using typed fake ports and synthetic data. Live Ollama calls, live JobSpy HTTP scraping, and live ATS browser runs are outside offline CI and tracked in owner Run-3 records ([project-status.md](./project-status.md), [known-issues.md](./known-issues.md)).
> **Owner:** `evidence maintainer`
> **Applicable Decision & Acceptance IDs:** `RI-D01`–`RI-D15`, `AC02`, `AC04`, `AC06`–`AC15`, `OD-09`–`OD-13`, `OD-25`, `OD-34`, `OD-40`, `EX-01`–`EX-10`, `JS-01`, `D21`, `D22`, `EF-AC06`, `EF-AC08`, `EF-AC11`, `AC03`, `AC30`, `AC43`, `AC47`–`AC48`, `R3-D1`–`R3-D6`
> **Current Links:** [README.md](../README.md) · [project-status.md](./project-status.md) · [architecture.md](./architecture.md) · [workflow.md](./workflow.md)

## 1. Baseline and Inspection Boundaries

_Superseded; the original is not retained in this repository._

## 2. Manifest and Marker Claim Rule

A dependency in `pyproject.toml` does not establish that its runtime surface exists. A pytest marker does not establish offline isolation. Verify a capability against its source, exercised entry point, and recorded checks.

## 3. Active Source Inventory

_Superseded; the original is not retained in this repository._

## 4. Synthetic Checks & Live Evidence Boundary

- **Offline Pipeline & Benchmarks (`1,564` tests, `7/7` suites PASS):** Typed fake ports (`LLMPort`, `LLMToolPort`, `JobSearchPort`, `MailPort`, `PagePort`, `CredentialStore`) supply deterministic résumé, JD, tailoring, form, mail, and browser responses with zero network, Ollama, or private-data calls. Temporary SQLite databases run migrations `0001`–`0006` (`v1 -> v2 -> v3` upgrade, CAS conflicts, immutable terminal triggers, `job_model_cache`, `posting_outcomes`, `submit_attempts`, and LangGraph `SqliteSaver` resume); pure resolver (`skills/domain/resolver.py`) evaluates qualifications with `0` DB/LLM calls; Patchright DOM and `react-select` tests run against local synthetic fixtures.
- **Limitations & Live Evidence Boundary:** JobSpy parsing (`JobSpy` 1.5.0 exposes only `is_remote`, projected as `"onsite"` when `False`), `title_level` fallback on compound titles, and real-world ATS DOM/PDF behavior are bounded by synthetic fixtures offline. Live Owner Run 3 (2026-12-15) confirmed zero-secret traces, preflight, and clean form exit, while uncovering `R3-F1`–`R3-F23` (see [project-status.md](./project-status.md)). FastAPI/SSE and a desktop UI remain absent (`api-events.md`).
