# Phase 3 — Native SQLite repositories, artifacts and Keychain

**Status:** APPROVED at Gate 2 (2026-11-29); ready to execute after phase 2 PASS. **Depends on:** phase 2 PASS. **Owner:** phase coder; independent architecture/security reviewers.
**Approved design:** §8.1–§8.5, §5.2, §5.4, §13 phase 3.
**Plan decisions:** PD-07.

## Goal and approved decisions

Add the one native SQLite database, versioned forward migrations, CAS candidate updates, job/terminal repositories, content-addressed artifact storage outside the checkout, a direct Keychain credential store and an owner-run, read-only legacy JSON importer. Legacy JSON remains authoritative; the running app does not cut over in this phase.

## Exact paths

Create:

- `src/job_automation/infrastructure/__init__.py`
- `src/job_automation/infrastructure/sqlite/__init__.py`
- `src/job_automation/infrastructure/sqlite/connection.py`
- `src/job_automation/infrastructure/sqlite/migrations.py`
- `src/job_automation/infrastructure/sqlite/migrations/0001_init.sql`
- `src/job_automation/infrastructure/sqlite/repositories.py`
- `src/job_automation/infrastructure/sqlite/legacy_import.py`
- `src/job_automation/infrastructure/keychain/__init__.py`
- `src/job_automation/infrastructure/keychain/store.py`
- `src/job_automation/infrastructure/fs/__init__.py`
- `src/job_automation/infrastructure/fs/artifacts.py`
- `tests/support/target_db.py`
- `tests/test_target_sqlite.py`
- `tests/test_target_legacy_import.py`
- `tests/test_target_keychain.py`
- `tests/test_target_artifacts.py`

Modify:

- `pyproject.toml` (package-data for `job_automation.infrastructure.sqlite = ["migrations/*.sql"]`)
- `tests/test_architecture_target.py` (sqlite3/keyring confinement)
- `docs/features/architecture-migration/acceptance-receipt.md`
- `docs/features/architecture-migration/receipts/phase-03.md`

Delete: none.

## Contracts

- `connection.py`: `connect(db_path: Path) -> sqlite3.Connection`; `row_factory=sqlite3.Row`, `foreign_keys=ON`, `journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL`. Connection per operation/thread; no connection shared across tasks; writes serialized by a bounded `asyncio.Lock`; no transaction across an await. All SQL parameterized.
- `migrations.py`: `SCHEMA_VERSION = 1`; `migrate(db_path, *, backup_dir) -> None` runs one transaction per version under an exclusive lock, creates a private backup, and refuses a database whose `schema_version` is newer than the code. Forward-only; no down-migration. DDL is exactly §8.2.
- `repositories.py`:
  - `SqliteCandidateRepository` — `load_active`, `save(candidate, expected_revision)` using the §8.3 CAS (`rowcount == 0` → `RevisionConflict`), `import_legacy`.
  - `SqliteSkillRepository` — skills/relations, alias uniqueness, approved/provenance.
  - `SqliteJobRepository` — `upsert`, `find(identity)`, `terminal_state`, `excluded_job_ids` (APPLIED/SKIPPED by job id and aliases).
  - `SqliteApplicationRepository` — minimal terminal/attempt rows (`record_terminal`, `record_attempt_marker`, `terminal_state`) without importing phase-7 application models; uses `shared.ApplicationState`/`TerminalState`.
  - `SqliteArtifactRepository` — artifact metadata insert/resolve.
- `artifacts.py`: `ArtifactStore(root)` writes atomically, hashes sha256, resolves only inside `root`, rejects `..`, absolute paths and symlinks, returns opaque IDs; file mode `0600`, directory `0700`.
- `store.py`: `KeychainCredentialStore(service)` implements set/get/delete through `keyring`; no plaintext fallback, no secret in logs or exceptions. SQLite stores only `credential_refs` (service/account).
- `legacy_import.py`: `LegacyJsonImporter(data_dir, db_path)` with `dry_run()` and `run()`; reads only the three explicit legacy JSON paths, requires an explicit profile choice when several hashes exist, preserves learned answers/explicit legal facts, maps `applied`→APPLIED and `skipped`→SKIPPED with recorded reason, is idempotent by content hash, backs up before writing and never deletes or rewrites a legacy file. The importer is **owner-run**; agents execute it only against synthetic fixtures in `tmp_path`.

## Tests and acceptance

`tests/support/target_db.py`: temp DB factory, migration helper, synthetic candidate/job/application builders. No real paths.

`tests/test_target_sqlite.py`:

- `test_single_database_and_required_pragmas` — AC04.
- `test_migrations_are_idempotent_and_forward_only` — AC04.
- `test_newer_schema_refuses_startup_without_json_fallback` — AC04, §8.5.
- `test_stale_backup_restore_is_refused_after_authoritative_writes` — AC04/AC45, §8.5: revisions, terminal history and attempt reservations block an older backup.
- `test_pre_cutover_fallback_requires_no_authoritative_write_record` — AC04/AC45, §8.5 fail-closed.
- `test_candidates_table_enforces_single_row` — AC01.
- `test_candidate_revision_and_schema_version_roundtrip` — AC06.
- `test_candidate_cas_conflict_preserves_both_updates` — AC08.
- `test_skill_relations_unique_constraints_and_cycle_rejection` — AC10 (DB constraints only; domain rule in phase 2).
- `test_terminal_jobs_excluded_by_alias_across_provider_url_change` — AC15.
- `test_restart_reconstructs_terminal_and_unresolved` — AC45.
- `test_attempt_marker_and_reservation_persist` — AC44.
- `test_skip_records_job_title_company_link_stage_and_reason` — AC38.
- `test_no_orm_or_checkpoint_tables` — AC04/AC27 boundary.
- `test_sqlite_stores_only_keychain_references` — AC46.

`tests/test_target_artifacts.py`:

- `test_artifact_path_containment_rejects_traversal_symlink_and_absolute_path` — AC05.
- `test_artifact_write_is_atomic_and_content_addressed` — AC05.
- `test_artifact_root_is_outside_checkout` — AC05.

`tests/test_target_legacy_import.py`:

- `test_dry_run_is_read_only_and_reports_profiles_without_choosing` — AC06.
- `test_import_is_idempotent_and_preserves_terminal_history` — AC06/AC45.
- `test_import_requires_explicit_profile_choice_and_records_conflicts` — AC06/AC08.
- `test_import_never_deletes_or_rewrites_legacy_files` — AC06.

`tests/test_target_keychain.py`:

- `test_fake_keychain_roundtrip_stores_no_plaintext_in_db_or_logs` — AC46.
- `test_keychain_failure_is_typed_and_never_falls_back_to_plaintext` — AC46.

`tests/test_architecture_target.py` additions:

- `test_sqlite3_is_confined_to_infrastructure_sqlite` — AC02.
- `test_keyring_is_confined_to_infrastructure_keychain` — AC02.

## Rollback

Delete the new infrastructure modules/tests and the receipt rows; drop only temporary databases created under `tmp_path`. No real database is created, no migration is run against the owner's app-data root, and legacy JSON is untouched. No runtime persistence flag is introduced (PD-12); legacy remains the only runtime path, so rollback is simply removing the target modules.

## Quality gates

```bash
.venv/bin/python -m compileall -q src tests
.venv/bin/python -m pytest -q --tb=short
.venv/bin/ruff check src tests
```

No frontend. Gates 4–5 verify: parameterized SQL only, no transaction across awaits, containment rejects symlinks, no real Keychain read, no real legacy file read, and no plaintext secret anywhere.

## Decision and acceptance coverage

| Decision | Acceptance | Exact planned evidence |
|---|---|---|
| A01 | AC01 | `test_target_sqlite.py::test_candidates_table_enforces_single_row` |
| A02 | AC02 | `test_architecture_target.py::test_sqlite3_is_confined_to_infrastructure_sqlite`, `::test_keyring_is_confined_to_infrastructure_keychain` |
| A04 | AC04, AC05 | `test_target_sqlite.py` migrations/pragmas tests; `test_target_artifacts.py` containment tests |
| A05 | AC06, AC08 | `test_target_sqlite.py::test_candidate_revision_and_schema_version_roundtrip`, `::test_candidate_cas_conflict_preserves_both_updates` |
| A06 | AC10 | `test_target_sqlite.py::test_skill_relations_unique_constraints_and_cycle_rejection` |
| A08 | AC15 | `test_target_sqlite.py::test_terminal_jobs_excluded_by_alias_across_provider_url_change` |
| A16 | AC38 | `test_target_sqlite.py::test_skip_records_job_title_company_link_stage_and_reason` |
| A20 | AC44, AC45 | `test_target_sqlite.py::test_attempt_marker_and_reservation_persist`, `::test_restart_reconstructs_terminal_and_unresolved` |
| A21 | AC46 | `test_target_keychain.py` both tests; `test_target_sqlite.py::test_sqlite_stores_only_keychain_references` |
| A23 | AC48 | compile/pytest/Ruff + two independent reviews |
