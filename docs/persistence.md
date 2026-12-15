# Persistence and Data Model

> **Scope / Area:** Data inventory, sensitivity & storage tiers (SQLite vs private filesystem vs macOS Keychain), target atomicity, CAS `revision`, forward/rollback migrations, and delete semantics
> **Product Stage:** Implemented: SQLite `application.db` (`0001`–`0006`: Candidate `schema_version = 3`, Skill Catalog, Job Search & `JobPreferences`, `pipeline_postings`, `job_model_cache`, `posting_outcomes`, `submit_attempts`), LangGraph `SqliteSaver` checkpoints (`run-state.db`), private documents/artifacts/traces, and single-service macOS Keychain (`job-automation`). Later tables (`job_matches`, `applications`, `runs`, `credential_refs`) remain on the roadmap.
> **Claim Status:** `implemented/exists` for SQLite migrations `0001`–`0006`, `run-state.db`, Candidate/Skill/Job/Tailoring/Form repositories, private original storage, and private advisory locks (`llm/inference.lock`, `jobs/search.lock`); `approved target` for subsequent normalized tables; `P03` and `P07` remain proposed.
> **Owner:** `persistence maintainer`
> **Applicable Decision & Acceptance IDs:** `A04`, `A05`, `A06`, `A20`, `A21`, `OD-25`–`OD-29`, `OD-40`, `AC04`–`AC08`, `AC10`, `AC15`, `AC38`, `AC44`–`AC46`, `P03`, `P07`, `RI-D01`, `RI-D14`
> **Current Links:** [README.md](../README.md) · [project-status.md](./project-status.md) · [architecture.md](./architecture.md) · [decisions.md](./decisions.md) · [security.md](./security.md) · [workflow.md](./workflow.md) · [source-notes.md](./source-notes.md)

---

### At a Glance: Where Data Lives

| File / Store | Location | Contents |
|---|---|---|
| Core SQLite DB | `<app_data_root>/application.db` (`0600`) | Candidate JSON + skills, jobs, cache, outcomes, submit ledger |
| Run Checkpointer | `<app_data_root>/run-state.db` (`0600`) | LangGraph resume checkpoints (deleted on clean finish; delete to clear resume) |
| Tailored Docs & Reports | `<app_data_root>/documents/` & `output/run-*/` | Tailored `.pdf`/`.txt`, `jd.json`, `chunks.json`, `job.json`, `match.json`, `writer_raw.json`, `report.json` |
| Traces & Locks | `<app_data_root>/traces/` & `*.lock` | Metadata-only JSONL LLM traces (`0600`) and advisory process locks |
| Passwords & Mail Secrets | macOS Keychain (`job-automation`) | Site account passwords & IMAP credentials (never in SQLite, JSON, or prompts) |

---

The v3 payload upgrade needs no DDL. Older v2 code fails closed on v3 rows; downgrading requires restoring a pre-upgrade database backup while the application is stopped.

## 1. Active Storage (Stages 1–4)

_Superseded; original not carried into this repository._

## 2. Data Inventory, Sensitivity & Storage Tiers (`Approved Target`)

| Data Category | Tables / Artifacts (`Approved Target`) | Sensitivity | Authoritative Storage Tier | Retention & Boundary |
|---|---|---|---|---|
| Mutable core state (`Candidate` JSON + relational metadata, `skills`, `skill_relations`, `job_preferences`, `jobs`, `job_aliases`, `job_search_runs`, `job_search_results`, `job_matches`, `applications`, `application_events`, `runs`, `schema_migrations`) | `application.db` (`sqlite3`, WAL, `foreign_keys=ON`, no ORM) | PII / Career / Audit | **SQLite** (`OD-40`, sole authority; `0001`–`0006` active) | Outside Git (`<app_data_root>`); survives restarts; terminal `APPLIED`/`SKIPPED` & `SUBMISSION_UNKNOWN` never purged by cache cleanup. |
| Binary documents, redacted diagnostics & advisory locks (`master/`, `applications/<job_id>/{resume,cover_letter}.pdf`, rotating redacted `logs/`, `llm/inference.lock`, `jobs/search.lock`) | `artifacts` table index + private files/locks on disk | High PII / Private | **Private filesystem** outside checkout (`<app_data_root>`) | Atomic write-then-rename; public DTOs carry opaque `artifact_id`s only; symlinks (`O_NOFOLLOW`) & path traversal rejected (`AC05`). |
| Credentials & account passwords | `credential_refs` / site accounts (site, candidate email, account identity, and Keychain reference) | Secret | **macOS Keychain** via `CredentialStore` (single `job-automation` keyring service, `infrastructure/secrets/credentials.py`) | Secrets NEVER stored in SQLite, JSON, LLM prompts, graph checkpoints, or logs (`A21`, `OD-28`–`OD-29`). |
| Run graph state (`implemented`, ticket `stage-31-langgraph-run`, `A12-R24`) | LangGraph `SqliteSaver` checkpoints in a separate private file `~/.local/share/job-automation/run-state.db` (mode `0600`, directory `0700`, never in git) | State IDs/revisions | **Private SQLite file, outside `application.db` and migrations** | No browser handles or secrets in checkpoints; resume after crash or restart. Deleting it only loses resumability. |
| Posting outcomes (`implemented`, migration `0006`) | `posting_outcomes` (append, unique `(run_id, posting_key, outcome)`) and `submit_attempts` (idempotency key reserved before a submit click) in `application.db` | Keys, reasons, version stamps, document refs | Private SQLite | Read rule: any `applied` row or terminal APPLIED identity -> `applied`; else the latest row by `id`; else the legacy `pipeline_postings` row (`tailored` -> `parked`). The attempt reservation is present. |

---

## 3. Logical Tables (Stages 1–4 Active and Proposed Later Scope)

- `schema_migrations`: applied migration version and name (`atomic`, forward-only; `0001`–`0006` applied).
- `candidates`: active `Candidate` aggregate (`candidate_id`, `schema_version`, `revision`, `is_active`, unique index `uq_candidates_single_active` (migration `0001`), JSON payload, `updated_at`) with Compare-And-Swap (`WHERE candidate_id = ? AND revision = ?`). Reads `schema_version in (1, 2, 3)` with deterministic in-memory `v1 -> v2 -> v3` upgrade, fails closed on `< 1` or `> 3`, and persists `schema_version = 3`. `Project.tech_stack` (optional string, stage 26) is absent in older payloads and loads as `None`; no schema bump.
- `artifacts` and `intake_reviews` (Stage 1): original résumé metadata and persisted Candidate review state (`gaps_json` carries `IntakeGap.detail`, `ambiguities_json`, `conflicts_json`).
- `skills`, `skill_relations` (Stage 2 `implemented/exists`): canonical industry-neutral catalog (`skill_id`, `canonical_name`, unique `normalized_name`, `aliases_json`), directed validated relations (`equivalent_to`, `implies`, `related_to`) with `source` (`seed`, `human`, `llm_validated`), `CHECK (source_skill_id <> target_skill_id)`, and `ON DELETE CASCADE` foreign keys. `ensure_seeded` (stage 26) validates the merged catalog in memory before any write (an invariant error writes nothing) and then upserts the seed row by row on every start; a partial write is repaired by the next `ensure_seeded`. Missing skills and relations are inserted, missing aliases are appended to existing rows, and an alias already used by another skill is skipped. Rows are matched by `normalized_name` and relations by source, target and type, so reruns are no-ops and no migration is needed.
- `job_preferences`, `jobs`, `job_aliases`, `job_search_runs`, `job_search_results` (Stages 3–4 `implemented/exists`): separate `JobPreferences` (`Candidate` 1:N, CAS `revision`, `ON DELETE RESTRICT`), normalized postings (`jobs`) with nonunique `fingerprint`/`terminal_fingerprint` indexes, sanitized `description_json`, validated `requirements_json`, and immutable `terminal_json` triggers (`preserve_terminal_job`, `prevent_terminal_job_delete`, `preserve_terminal_identity`), owned `job_aliases` (`ON DELETE RESTRICT`), checkpointed `job_search_runs` (partial unique `uq_job_search_runs_current` per profile, phase check constraint, pinned `preparation_contract`), and ordered `job_search_results` (`pending`/`ready`/`unresolved` + reason check constraint, `UNIQUE(run_id, queue_position)`).
- `pipeline_postings` (`0004`, `implemented/exists`): one row per posting the run pipeline decided on (`fingerprint` PK, `apply_key`, `outcome` `skipped`|`tailored`, `reason`, `run_id`, `recorded_at`). **Insert-only** (triggers block `UPDATE` and `DELETE`). It is still written first-outcome-wins with the new outcome vocabulary, so an older reader keeps skipping the key (fail-closed). The run no longer reads it for decisions except as the legacy fallback: a legacy `tailored` row reads as `parked`, a skip reason reads as a skipped outcome with no version stamp.
- `posting_outcomes` and `submit_attempts` (`0006`, `implemented/exists`, additive): `posting_outcomes` is append-only history of what a run decided per posting (`run_id`, `posting_key`, `outcome` `applied`|`parked`|`failed`|`skipped`, `reason`, `detail`, extractor/matcher/catalog/profile version stamps, `documents_json`, `artifact_dir`, `UNIQUE (run_id, posting_key, outcome)`, index on `(posting_key, id)`). Read rule: any `applied` row or terminal `APPLIED` identity wins; else the newest row by `id`; else the legacy row. A skip whose stamp differs from the current one is re-evaluated (reasons `extraction_invalid`, `hard_*`, `skills_below_60`, `form:*`); a parked posting is offered for resolution instead of being reported as applied; a failed posting is retried on resume up to 3 times, then parked `RETRY_LIMIT`. `submit_attempts` (`idem_key` PK) reserves a submit before the click so a replay never clicks twice. Run checkpoints live in `<app_data_root>/run-state.db` (LangGraph-owned schema, 0600, not a migration, outside Git; deleted per run on a clean finish, at most 20 unfinished runs kept).
- `job_model_cache` (`0005`, `implemented/exists`): extracted `JobModel` JSON keyed by `(jd_sha256, prompt_version)`; a hit costs 0 model calls. Bumping the extraction prompt version invalidates it.
- Tailored documents (private filesystem, `implemented/exists`): `documents/<job_id>/<kind>-<revision>.json` with `text`, `flags`, `sha256` and `evidence_sha256` (the draft digest). An unchanged digest reuses the stored pair with 0 calls; `writer_raw.json` is kept in the posting folder (stage 31). Run outputs (`output/run-*/<key>/`: `jd.json`, `chunks.json`, `job.json`, `match.json`, `resume|letter.txt|pdf`, `report.json`) are written per run outside Git, with `report.json` carrying `form_site`, `form_site_landed`, `loop_stop`, and `counts`. `match.json` (stage 28) carries `matched`, `missing` (labelled groups with `importance`), `years` (`required`, `candidate`, `status`) and `degree` (`required`, `status`) on every result; no `unchecked` key. Old run folders keep `unchecked`. No code reads `match.json` back, so reverting the stage 28 commit is a complete rollback and leaves the caches valid.
- `job_matches` (`approved target`, absent): potential compatibility scores & gaps (`candidate_revision` + `job_revision`).
- `applications`, `application_events` (`approved target`, absent): lifecycle state, permanent exclusion (`APPLIED` / `SKIPPED`), `SUBMISSION_UNKNOWN` attempt reservation, answers, `artifact_id`s.
- `runs`, `credential_refs` (`approved target`, absent): future application run target/metrics; Keychain reference keys only.

---

## 4. Atomicity, Revision, Migration, Rollback & Delete Semantics (`Approved Target`)

- **Transactions & Concurrency:** Short explicit `sqlite3` transactions only; **never** hold a DB transaction or lock across LLM inference or Patchright browser waits. Bounded busy timeout + single-writer coordination (`P03`).
- **Revision / CAS (`A05`, `AC08`, `RI-D14`):** Every `Candidate` update checks `expected_revision` and increments `revision` atomically; stale writes fail closed (`StaleRevisionError`) without overwriting newer facts.
- **Forward Migration & Rollback (`OD-40`, `OD-26`–`OD-27`):**
  - Migrations run forward-only with app stopped and private pre-migration backup. Newer schema versions refuse startup rather than corrupting data.
  - Rollback uses compatible backups while stopped and **never** restores stale JSON or an older DB over newer authoritative writes (`APPLIED`, `SKIPPED`, `SUBMISSION_UNKNOWN`).
  - Legacy JSON import (`JsonCandidateStore`, `JsonApplicationStore`, `JsonSkippedJobStore`) runs read-only dry-run first, rejects symlinks, requires explicit profile choice, and has **no runtime JSON fallback** after cutover (`OD-40`).
- **Delete Semantics (`A16`, `AC38`, `AC46`):**
  - `SKIP_JOB` deletes **only** that job's generated tailored résumé/cover letter; never deletes the master résumé, other jobs' files, or terminal audit rows.
  - Keychain transfer (`OD-28`–`OD-29`) preserves successful items, restores & verifies any failed item's prior value with a secret-free error, and **never** bulk-deletes.

---

## 5. Synthetic End-to-End Scenarios

### Happy Path (Synthetic)
In a disposable intake SQLite database, a client saves a Candidate at the expected revision, increasing it by one. After restart, the repository loads the saved Candidate and typed review state.

### Negative Failure Scenario (Synthetic): Stale Revision Conflict Without Overwrite
1. Client A and Client B both read synthetic `Candidate` at `revision=4`.
2. Client A updates `email` and commits `revision=5`.
3. Client B attempts `save(candidate_with_old_facts, expected_revision=4)`.
4. **Expected Outcome:** The guarded update affects zero rows and the transaction raises `StaleRevisionError`. The newer revision survives and must be reloaded before editing.
