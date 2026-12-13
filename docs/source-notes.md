# Sources, Evidence, and Limitations

> **Scope / Area:** Source inventory, verification evidence, and claim boundaries for active Stages 1–4 (`resume-intake-skill-intelligence`, `resume-extraction-nested-schema-and-links`, and `job-search-and-preferences`).
> **Product Stage:** Stages 1–4 (`Resume Intake & Candidate` v2, `Skill Catalog & Qualification Resolution`, `Job Search & JobPreferences`, and `Job Requirements Extraction`).
> **Claim Status:** `implemented/exists` for checked Stages 1–4 intake, migration, skill-intelligence, job-search, and job-requirements paths. Live Ollama extraction/relation proposal/job inference (`EX-06`), live JobSpy HTTP board scraping, and later terminal workflow stages are outside the offline evidence.
> **Owner:** `evidence maintainer`
> **Applicable Decision & Acceptance IDs:** `RI-D01`–`RI-D15`, `AC02`, `AC04`, `AC06`–`AC15`, `OD-09`–`OD-13`, `OD-25`, `OD-34`, `OD-40`, `EX-01`–`EX-10`, `JS-01`, `D21`, `D22`, `EF-AC06`, `EF-AC08`, `EF-AC11`, `AC03`, `AC30`, `AC43`, `AC47`–`AC48`
> **Current Links:** [Architecture](./architecture.md) · [Terminal workflow](./workflow.md)

## 1. Baseline and Inspection Boundaries

_Superseded; the original is not retained in this repository._

## 2. Manifest and Marker Claim Rule

A dependency in `pyproject.toml` does not establish that its runtime surface exists. A pytest marker does not establish offline isolation. Verify a capability against its source, exercised entry point, and recorded checks.

## 3. Active Source Inventory

_Superseded; the original is not retained in this repository._

## 5. Synthetic Checks

- **Intake, Skill Intelligence & Job Search:** Typed fake ports (`LLMPort`, `JobSearchPort`, `JobQueryExpansionPort`, `JobExtractionPort`) supply structured résumé, skill-relation, board-row, query-expansion, and job-requirements payloads in synthetic offline tests (see latest gate run, zero live JobSpy HTTP or Ollama calls). Temporary SQLite databases run migrations `0001`–`0005`, verify `v1 -> v2` upgrades, CAS conflicts, immutable terminal triggers, and chunked queue/result recovery; pure resolver (`skills/domain/resolver.py` `resolve_skill_qualification(s)`) evaluates skill qualifications with `0` DB/LLM calls.
- **Limitations & evidence boundary:** Provider parsing and JobSpy behavior are verified against synthetic rows and installed `JobSpy` 1.5.0 signatures only; because `JobSpy` 1.5.0 exposes only `is_remote` (leaving `work_from_home_type` unpopulated), `JobSpyAdapter` projects `is_remote=False` as `"onsite"` (non-remote) and under Design v5 Option B a `hybrid` scope admits `hybrid | onsite` with matching city/region/country while `remote` stays strict and `work_mode=None` stays rejected. `title_level` falls back to the first target when multiple level words appear (e.g., `Lead Senior Engineer`). Python 3.11/3.12 CI was not executed locally (`Python 3.13.15` local run). A manifest-only claim of a working FastAPI, Stage 5 matcher, or Playwright integration fails the source-and-entry-point check.
