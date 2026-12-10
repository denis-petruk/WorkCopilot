CREATE TABLE pipeline_postings (
    fingerprint TEXT PRIMARY KEY,
    apply_key TEXT,
    outcome TEXT NOT NULL,
    reason TEXT,
    run_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE TRIGGER pipeline_postings_insert_only BEFORE UPDATE ON pipeline_postings
BEGIN
    SELECT RAISE(ABORT, 'pipeline history is insert-only');
END;
CREATE TRIGGER pipeline_postings_no_delete BEFORE DELETE ON pipeline_postings
BEGIN
    SELECT RAISE(ABORT, 'pipeline history is insert-only');
END;
