CREATE TABLE board_catalog (
  slug TEXT PRIMARY KEY CHECK (length(slug) BETWEEN 1 AND 100),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
  listed_at TEXT, job_count INTEGER CHECK (job_count >= 0), last_error TEXT, added_at TEXT NOT NULL);
