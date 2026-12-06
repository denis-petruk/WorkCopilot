CREATE TABLE skills (
    skill_id TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE skill_relations (
    source_skill_id TEXT NOT NULL REFERENCES skills(skill_id) ON DELETE CASCADE,
    target_skill_id TEXT NOT NULL REFERENCES skills(skill_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL CHECK (relation_type IN ('equivalent_to', 'implies', 'related_to')),
    source TEXT NOT NULL CHECK (source IN ('seed', 'human', 'llm_validated')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_skill_id, target_skill_id, relation_type),
    CHECK (source_skill_id <> target_skill_id)
);

CREATE INDEX ix_skill_relations_target ON skill_relations(target_skill_id);
