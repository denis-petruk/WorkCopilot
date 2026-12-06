CREATE TABLE artifacts (
    artifact_id TEXT PRIMARY KEY,
    candidate_id TEXT,
    kind TEXT NOT NULL CHECK (kind = 'master_resume'),
    status TEXT NOT NULL CHECK (status IN ('pending_import', 'active', 'superseded')),
    media_type TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK (byte_size > 0),
    rel_path TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE candidates (
    candidate_id TEXT PRIMARY KEY,
    schema_version INTEGER NOT NULL CHECK (schema_version >= 1),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    intake_status TEXT NOT NULL CHECK (intake_status IN ('draft', 'in_review', 'ready')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    master_artifact_id TEXT REFERENCES artifacts(artifact_id) ON DELETE RESTRICT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    confirmed_at TEXT
);

CREATE UNIQUE INDEX uq_candidates_single_active ON candidates(is_active) WHERE is_active = 1;

CREATE TABLE intake_reviews (
    candidate_id TEXT PRIMARY KEY REFERENCES candidates(candidate_id) ON DELETE CASCADE,
    base_revision INTEGER NOT NULL CHECK (base_revision >= 0),
    artifact_id TEXT REFERENCES artifacts(artifact_id) ON DELETE SET NULL,
    upfront_facts_reviewed INTEGER NOT NULL CHECK (upfront_facts_reviewed IN (0, 1)),
    gaps_json TEXT NOT NULL,
    ambiguities_json TEXT NOT NULL,
    conflicts_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
