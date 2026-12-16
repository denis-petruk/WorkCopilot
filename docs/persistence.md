# Persistence & Data Model

If you need to debug stored state, add a column, or inspect a run folder, this guide explains **where data lives**, **why it is split across four storage tiers**, and **the safety rules every repository follows**.

---

## Where Data Lives (At a Glance)

All runtime data stays outside Git inside your private `<app_data_root>` (default `~/.local/share/job-automation`, overridable via `JOB_AGENT_APP_DATA_ROOT`) and the OS Keychain. Private directories use `0700` permissions and files use `0600`.

| Tier | Location | What It Stores | Why It Lives Here |
| --- | --- | --- | --- |
| **Core SQLite DB** | `<app_data_root>/application.db` (`0600`) | Candidate profile JSON, skill catalog, job preferences, normalized jobs, JD cache, outcomes, and submit ledger | Single source of truth with transactions, foreign keys, and optimistic locking |
| **Run Checkpointer** | `<app_data_root>/run-state.db` (`0600`) | LangGraph `SqliteSaver` pause/resume state | Kept separate from `application.db` migrations; deleting it only clears resumability |
| **Private Files** | `<app_data_root>/{artifacts,documents,traces,*.lock}` & `output/run-*/` | Uploaded master résumé, cached tailored drafts, per-run PDFs/reports, metadata-only JSONL traces, and advisory locks | Binary PDFs and append-only logs stay cleanly out of SQLite |
| **OS Keychain** | System keyring (`job-automation` service) | Site login passwords and IMAP credentials | Secrets never touch SQLite, JSON files, prompts, or checkpoints |

---

## Core SQLite Tables (`application.db`)

`application.db` uses native Python `sqlite3` in **WAL mode** with `foreign_keys = ON`, parameterized `?` queries, and numbered forward-only SQL migrations (`0001`–`0006` in `src/job_automation/infrastructure/storage/migrations/`).

### Candidate & Skills
- **`schema_migrations`**: Tracks applied migration versions (`0001`–`0006`). Startup refuses to open a database from a newer schema version rather than corrupting data.
- **`candidates`**: Stores the single active `Candidate` aggregate (`candidate_id`, `schema_version`, `revision`, `is_active`, JSON payload, `updated_at`), enforced by a unique index on the active row. Reads payload versions `1`, `2`, and `3` with deterministic in-memory `v1 → v2 → v3` upgrades, fails closed on unknown versions, and persists `schema_version = 3`.
- **`artifacts` & `intake_reviews`**: Metadata for uploaded master résumé files (referenced by opaque `artifact_id`, never exposing arbitrary filesystem paths) plus review gaps, ambiguities, and merge conflicts.
- **`skills` & `skill_relations`**: The canonical industry-neutral skill catalog (`canonical_name`, unique `normalized_name`, `aliases_json`) and validated directed edges (`equivalent_to`, `implies`, `related_to`, no self-loops or invalid cycles). On startup, `ensure_seeded` validates the merged seed in memory first and idempotently upserts missing skills, aliases, and relations without needing a migration.

### Job Search, Caching & Outcomes
- **`job_preferences`**: Saved search targets (1:N with `Candidate`), optimistic `revision`, and `ON DELETE RESTRICT`. Stored separately from the candidate's confirmed legal answers.
- **`jobs` & `job_aliases`**: Normalized job postings with sanitized description JSON, extracted requirements JSON, and SQLite triggers (`preserve_terminal_job`, `prevent_terminal_job_delete`, `preserve_terminal_identity`) that make terminal `APPLIED`/`SKIPPED` records immutable.
- **`job_search_runs` & `job_search_results`**: Checkpointed discovery state and ordered queue rows (`pending`, `ready`, `unresolved`).
- **`pipeline_postings`** (migration `0004`): Insert-only historical record of pipeline outcomes (triggers block `UPDATE` and `DELETE`). Kept for backward compatibility; the run graph reads it only as a legacy fallback (a legacy `tailored` row reads as `parked`).
- **`job_model_cache`** (migration `0005`): Cached `JobModel` extraction JSON keyed by `(jd_sha256, prompt_version)`. A cache hit costs zero model calls; bumping the extraction prompt version invalidates stale rows automatically.
- **`posting_outcomes` & `submit_attempts`** (migration `0006`):
  - `posting_outcomes` is an append-only log of what each run decided per posting (`applied`, `parked`, `failed`, `skipped`) along with reason, detail, version stamps (extractor, matcher, catalog, profile), document refs, and artifact directory. Read precedence: any `applied` row or terminal `APPLIED` identity always wins; otherwise the latest row by `id` wins. When a skip's version stamps differ from current versions, the posting is automatically re-evaluated on the next run.
  - `submit_attempts` reserves an idempotency key (`idem_key` primary key) *before* any submit click so a crash or `run --resume` can never click submit twice.

---

## Run Checkpoints & Output Folders

### LangGraph Checkpoints (`run-state.db`)
- Owned exclusively by LangGraph's `SqliteSaver`, outside `application.db` migrations.
- Stores only minimal state IDs, counts, and revisions—**never** browser handles, passwords, or OTPs.
- Each run's checkpoint thread is deleted automatically when the run finishes cleanly (up to 20 unfinished runs are retained). Removing `run-state.db` (`-wal`, `-shm`) only clears pending resumes; all recorded outcomes in `application.db` stay intact.

### Tailored Draft Cache & Per-Run Outputs
- **Draft cache (`<app_data_root>/documents/<job_id>/<kind>-<revision>.json`)**: Stores tailored document text, flags, `sha256`, and `evidence_sha256` (which includes both `TAILORING_VERSION` and `RESUME_RENDERER_VERSION`). An unchanged digest reuses the cached pair with zero writer calls; changing either the prompt or the renderer invalidates the cache.
- **Run outputs (`output/<run_id>/<posting_key>/`)**: Written per run (`0600`) with:
  - `jd.json` — raw fetched job description
  - `chunks.json` — deterministic sections from `chunk_jd`
  - `job.json` — extracted `JobModel`
  - `match.json` — deterministic match breakdown carrying `matched`, `missing` (labeled groups with `importance`), `years` (`required`, `candidate`, `status`), and `degree` (`required`, `status`), with no `unchecked` key
  - `writer_raw.json` — unmodified model draft, any gate revision, and dropped-bullet count
  - `resume.txt`, `letter.txt`, `resume.pdf`, `letter.pdf` — tailored documents (note that `resume.pdf` may omit lowest-priority bullets trimmed by 1-page auto-fit that remain in `resume.txt`)
  - `report.json` (at the run folder root) — single deduplicated summary row per posting with `form_site`, `form_site_landed`, outcomes, `counts`, and `loop_stop`; `counts.duplicates` counts duplicate occurrences and `counts.parked` reflects distinct final parked postings

---

## Concurrency, Migrations & Safe Deletion Rules

1. **Short transactions only:** Every repository opens a brief explicit `sqlite3` transaction and commits immediately. **Never** hold a database transaction or lock across an Ollama call, Patchright browser wait, or human pause.
2. **Optimistic locking (CAS):** Updating a `Candidate` or `JobPreferences` record uses `WHERE id = ? AND revision = ?`. If another write bumped `revision` first, the update affects zero rows and raises `StaleRevisionError` instead of silently overwriting newer facts.
3. **Atomic private writes & path safety:** Private files are written via `mkstemp` + `fsync` + `os.replace` (`0600`). Path resolution rejects directory traversal and symlinks (`O_NOFOLLOW`).
4. **Forward-only migrations & safe rollbacks:** Migrations run only while the app is stopped. To roll back a schema or payload upgrade (for example `v3` back to `v2`), restore a pre-upgrade backup while stopped—never overwrite newer terminal `APPLIED`/`SKIPPED` records with stale files.
5. **Narrow deletion boundaries:**
   - Skipping a job cleans up only that job's tailored files—never the master résumé, other jobs' folders, or terminal audit rows.
   - `python -m job_automation reset --yes` archives `application.db` so you can start fresh (also remove `run-state.db*` if you want to clear old resumable runs).
   - Keychain operations never bulk-delete credentials; failed updates preserve prior entries and emit secret-free error codes.
