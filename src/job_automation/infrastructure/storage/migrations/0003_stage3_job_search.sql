CREATE TABLE job_preferences (
    preferences_id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision > 0),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX ix_job_preferences_candidate ON job_preferences(candidate_id);
CREATE TABLE jobs (
    job_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL CHECK (revision > 0),
    fingerprint TEXT,
    canonical_provider TEXT NOT NULL,
    canonical_provider_job_id TEXT NOT NULL,
    posting_json TEXT NOT NULL,
    description_json TEXT,
    requirements_json TEXT,
    terminal_json TEXT,
    terminal_fingerprint TEXT
);
CREATE INDEX ix_jobs_fingerprint ON jobs(fingerprint);
CREATE INDEX ix_jobs_terminal_fingerprint ON jobs(terminal_fingerprint) WHERE terminal_json IS NOT NULL;
CREATE TRIGGER preserve_terminal_job BEFORE UPDATE OF terminal_json ON jobs
WHEN OLD.terminal_json IS NOT NULL AND NEW.terminal_json IS NOT OLD.terminal_json
BEGIN
    SELECT RAISE(ABORT, 'terminal history is immutable');
END;
CREATE TRIGGER prevent_terminal_job_delete BEFORE DELETE ON jobs
WHEN OLD.terminal_json IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'terminal history is immutable');
END;
CREATE TRIGGER preserve_terminal_identity BEFORE UPDATE OF fingerprint, terminal_fingerprint, canonical_provider, canonical_provider_job_id ON jobs
WHEN OLD.terminal_json IS NOT NULL AND (NEW.fingerprint IS NOT OLD.fingerprint OR
    NEW.terminal_fingerprint IS NOT OLD.terminal_fingerprint OR
    NEW.canonical_provider IS NOT OLD.canonical_provider OR
    NEW.canonical_provider_job_id IS NOT OLD.canonical_provider_job_id)
BEGIN
    SELECT RAISE(ABORT, 'terminal identity is immutable');
END;
CREATE TABLE job_aliases (
    provider TEXT NOT NULL,
    provider_job_id TEXT NOT NULL,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE RESTRICT,
    url TEXT NOT NULL,
    PRIMARY KEY(provider, provider_job_id)
);
CREATE INDEX ix_job_aliases_job ON job_aliases(job_id);
CREATE TABLE job_search_runs (
    run_id TEXT PRIMARY KEY,
    preferences_id TEXT NOT NULL REFERENCES job_preferences(preferences_id) ON DELETE RESTRICT,
    preferences_revision INTEGER NOT NULL CHECK(preferences_revision > 0),
    revision INTEGER NOT NULL CHECK(revision > 0),
    is_current INTEGER NOT NULL CHECK(is_current IN (0, 1)),
    phase TEXT NOT NULL CHECK(phase IN ('queueing', 'preparing', 'interrupted_queueing', 'interrupted_preparing', 'complete', 'partial')),
    preparation_contract TEXT NOT NULL,
    coverage_json TEXT NOT NULL,
    expected_queue_count INTEGER NOT NULL CHECK(expected_queue_count >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX uq_job_search_runs_current ON job_search_runs(preferences_id) WHERE is_current = 1;
CREATE TABLE job_search_results (
    run_id TEXT NOT NULL REFERENCES job_search_runs(run_id) ON DELETE RESTRICT,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE RESTRICT,
    job_revision INTEGER NOT NULL CHECK(job_revision > 0),
    queue_position INTEGER NOT NULL CHECK(queue_position > 0),
    extraction_status TEXT NOT NULL CHECK(extraction_status IN ('pending', 'ready', 'unresolved')),
    reason TEXT,
    PRIMARY KEY(run_id, job_id),
    UNIQUE(run_id, queue_position),
    CHECK((extraction_status = 'unresolved' AND reason IS NOT NULL) OR (extraction_status != 'unresolved' AND reason IS NULL))
);
