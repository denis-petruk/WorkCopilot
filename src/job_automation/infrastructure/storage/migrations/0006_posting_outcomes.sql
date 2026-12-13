CREATE TABLE posting_outcomes (
  id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, posting_key TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK (outcome IN ('applied','parked','failed','skipped')),
  reason TEXT, detail TEXT, extractor_version TEXT, matcher_version TEXT, catalog_rev TEXT, profile_rev TEXT,
  documents_json TEXT, artifact_dir TEXT, created_at TEXT NOT NULL,
  UNIQUE (run_id, posting_key, outcome));
CREATE INDEX ix_posting_outcomes_key ON posting_outcomes (posting_key, id);
CREATE TABLE submit_attempts (idem_key TEXT PRIMARY KEY, run_id TEXT NOT NULL, posting_key TEXT NOT NULL, reserved_at TEXT NOT NULL);
