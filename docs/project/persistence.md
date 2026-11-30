# Persistence and data model

## Decisions
Use native Python `sqlite3`, one `application.db`, WAL, foreign keys per connection, parameterized SQL, short explicit transactions and versioned SQL migrations; no ORM/SQLAlchemy/Alembic. Single local user, two async workers; SQLite permits concurrent readers but only one writer at a time. Configure bounded busy timeout, avoid cross-thread connection misuse, and choose a connection-per-operation/thread approach or serialized writes after design review. No transaction around network/LLM/browser. `InMemorySaver` for graph checkpointing; no restart recovery of in-flight graph. Credentials macOS Keychain via `CredentialStore`, not a custom password vault. Files/logs outside Git.

## Proposed logical tables (exact DDL approved at design gate)
| Table | Purpose / required invariants |
|---|---|
| `schema_migrations` | Version, applied time; atomic migration or explicit failure; backup private and safe. |
| `candidates` | One active aggregate JSON, ID, `schema_version`, `revision`, updated timestamp. Compare-and-swap revision in update; merge typed reusable facts, retry conflict safely. |
| `skills` | Stable ID, canonical normalized unique name, aliases via JSON or alias table; industry independent. |
| `skill_relations` | Source/target IDs, typed direction, provenance, unique constraint; no invalid inheritance cycle. |
| `jobs` | Stable identity, provider IDs/aliases, canonical URL, fingerprint, normalized data/requirements; unique constraints with cautious collision policy. |
| `job_matches` | Job/candidate revision/score version, score, decision, evidence, gaps. |
| `applications` | Job ID, lifecycle/terminal state, run ID, reason/stage, answers and artifact IDs/paths, attempt marker, confirmed outcome evidence. Unique active/permanent exclusion identity. |
| `runs` | Target, status, timestamps, summary and expansion count. |
| `credential_refs` | Optional site/account key and Keychain reference only; no passwords/tokens. |

Use structured relational identity/status fields and JSON where aggregate or payload retrieval is atomic. Candidate nested entities are NOT separate SQL tables by default. `CandidateSkill` and `SkillExperience` live in aggregate with catalog references; no duplicate canonical skills. Job aliases may need separate indexed relation after research. Permanent APPLIED/SKIPPED history survives Candidate updates and restarts. Unknown submission outcomes separately excluded until reconciled. Do not destroy historical rows in cache cleanup. Persist only useful state; no event sourcing or durable SSE journal required; critical user pending state survives disconnect while backend active.

## Private directory proposal
```text
<app_data_root>/
  application.db       # plus SQLite -wal/-shm while active
  documents/
    master/
    applications/<job_id>/resume.pdf
    applications/<job_id>/cover_letter.pdf
  logs/
  cache/               # only if justified, non-authoritative
```
On macOS default app support directory; configurable root outside checkout. Use private permissions, validated canonical paths/opaque artifact IDs, atomic writes, no symlink/path traversal. Do not delete master or unrelated files. SQLite is not encrypted by default; protect candidate data via private directory, OS protections and no Git/cloud sync by default. File paths in public DTOs are opaque IDs, not absolute paths.

## Repository contracts and migration
CandidateRepository load/save expected revision, JobRepository identities/search, SkillRepository lookup/relations, ApplicationRepository lifecycle/permanent exclusion, RunRepository if needed. Define small typed Protocols by use case; no BaseRepository or ORM; concrete SQL in adapter only. Migration from `JsonCandidateStore`, `JsonApplicationStore`, `JsonSkippedJobStore` uses explicit dry-run counts, validation, idempotent import, stable IDs, backup and verification; do not read actual runtime files during agentic development. Synthetic migration fixtures only. Existing encrypted credential vault may require owner-operated local transfer via Keychain APIs; never print secrets, never silently fall back to plaintext; leave legacy private data intact until owner explicitly authorizes cleanup. Keep old import bridges until tests and migration parity pass.
