-- Tables of older versions that nothing reads or writes. The profile and the application history stay.
DROP TABLE job_search_results;
DROP TABLE job_search_runs;
DROP TABLE job_aliases;
DROP TABLE jobs;
DROP TABLE job_preferences;
DROP TABLE skill_relations;
DROP TABLE skills;
DROP TABLE pipeline_postings;
DROP TABLE job_model_cache;
DROP TABLE submit_attempts;
DROP TABLE board_catalog;
DROP TABLE intake_reviews;
-- candidates pointed at artifacts, so it is copied without that column
CREATE TABLE candidates_new (
    candidate_id TEXT PRIMARY KEY,
    schema_version INTEGER NOT NULL CHECK (schema_version >= 1),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    intake_status TEXT NOT NULL CHECK (intake_status IN ('draft', 'in_review', 'ready')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    confirmed_at TEXT
);
INSERT INTO candidates_new
SELECT candidate_id, schema_version, revision, intake_status, is_active, payload_json, created_at, updated_at, confirmed_at
FROM candidates;
DROP TABLE candidates;
ALTER TABLE candidates_new RENAME TO candidates;
CREATE UNIQUE INDEX uq_candidates_single_active ON candidates(is_active) WHERE is_active = 1;
DROP TABLE artifacts;
ALTER TABLE posting_outcomes DROP COLUMN artifact_dir;
