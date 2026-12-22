BEGIN TRANSACTION;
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
INSERT INTO "artifacts" VALUES('art-266351b001714d9c9291c6afc2acf98c','cand-f220bc8b6463499d9171b7bba5b7165c','master_resume','active','application/pdf','resume.pdf','d71899f9a50db21480f8cc074fc70b17a6dc76e97b8bf77a80794e22b0249c53',1523,'artifacts/master/art-266351b001714d9c9291c6afc2acf98c.pdf','2026-12-22T09:01:46.181676+00:00','2026-12-22T09:01:46.199728+00:00');
CREATE TABLE board_catalog (
  slug TEXT PRIMARY KEY CHECK (length(slug) BETWEEN 1 AND 100),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
  listed_at TEXT, job_count INTEGER CHECK (job_count >= 0), last_error TEXT, added_at TEXT NOT NULL);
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
INSERT INTO "candidates" VALUES('cand-f220bc8b6463499d9171b7bba5b7165c',3,1,'in_review',1,'art-266351b001714d9c9291c6afc2acf98c','{"personal_info":{"first_name":"Alex","middle_name":null,"last_name":"Example","preferred_name":null,"location":null,"phone_number":"(555) 010-0100","email":"alex@example.test","date_of_birth":null},"application_profile":{"work_authorizations":[],"notice_period_days":0,"available_from":null,"pronouns":null},"professional_summary":null,"links":[],"employment":[{"employment_id":"emp-7398adc0a181437bb1a509e745e34aac","company":"Example Labs","positions":[{"start_date":"2022","end_date":null,"position_id":"pos-75c18c965a294f028a1d29baf035d117","title":"Developer","employment_type":null,"location":null,"is_current":true,"highlights":["Built internal tools in Python."]}]}],"projects":[],"skills":[{"candidate_skill_id":"csk-266e8dc0318e40b58f45b73c298fe3ae","name":"Python","source_category":"Languages","position_ids":[],"project_ids":[],"education_ids":[],"credential_ids":[]}],"education":[],"credentials":[],"languages":[],"interests":[],"confirmed_fields":[],"cleared_fields":[],"deleted_entity_keys":[]}','2026-12-22T09:01:46.199728+00:00','2026-12-22T09:01:46.199728+00:00',NULL);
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
INSERT INTO "intake_reviews" VALUES('cand-f220bc8b6463499d9171b7bba5b7165c',1,'art-266351b001714d9c9291c6afc2acf98c',0,X'5B7B226761705F6964223A226761702D356336383736313133343766333961626238623165303033353261613634633130373066656361336231346563303331653764343435373634356531663537342D30222C226669656C645F6B6579223A22706572736F6E616C5F696E666F2E6C6F636174696F6E2E636F756E747279222C22726561736F6E223A2272657175697265645F666163745F6D697373696E67222C22626C6F636B696E67223A747275652C2264657461696C223A6E756C6C7D2C7B226761705F6964223A226761702D343636316132623537616335356639326432326164626430373736643439333436636136643232376261393039346165383264373565326138363238363734662D30222C226669656C645F6B6579223A22706572736F6E616C5F696E666F2E646174655F6F665F6269727468222C22726561736F6E223A226C6F63616C5F666163745F6D697373696E67222C22626C6F636B696E67223A66616C73652C2264657461696C223A6E756C6C7D2C7B226761705F6964223A226761702D393730623436366532396164623434393162616239663639653364636438626163616638663730643937353064623934356638333735353932363264393536312D30222C226669656C645F6B6579223A22706572736F6E616C5F696E666F2E6C6F636174696F6E2E63697479222C22726561736F6E223A226C6F63616C5F666163745F6D697373696E67222C22626C6F636B696E67223A66616C73652C2264657461696C223A6E756C6C7D2C7B226761705F6964223A226761702D356362386230626132623031613233333436393762313639303233653034613763313536623635653964633132353938383133666233383465376233666639342D30222C226669656C645F6B6579223A22706572736F6E616C5F696E666F2E6C6F636174696F6E2E726567696F6E222C22726561736F6E223A226C6F63616C5F666163745F6D697373696E67222C22626C6F636B696E67223A66616C73652C2264657461696C223A6E756C6C7D5D',X'5B5D',X'5B5D','2026-12-22T09:01:46.199728+00:00');
CREATE TABLE job_aliases (
    provider TEXT NOT NULL,
    provider_job_id TEXT NOT NULL,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE RESTRICT,
    url TEXT NOT NULL,
    PRIMARY KEY(provider, provider_job_id)
);
CREATE TABLE job_model_cache (
    jd_sha256 TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (jd_sha256, prompt_version)
);
CREATE TABLE job_preferences (
    preferences_id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision > 0),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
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
CREATE TABLE pipeline_postings (
    fingerprint TEXT PRIMARY KEY,
    apply_key TEXT,
    outcome TEXT NOT NULL,
    reason TEXT,
    run_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
INSERT INTO "pipeline_postings" VALUES('{"company":"jobs.example.test/done?","title":"apply-key","location":{"country_code":null,"region":null,"city":"apply-key"}}',NULL,'applied',NULL,'old-run','2026-12-22T09:01:46.205579+00:00');
INSERT INTO "pipeline_postings" VALUES('{"company":"jobs.example.test/waiting?","title":"apply-key","location":{"country_code":null,"region":null,"city":"apply-key"}}',NULL,'parked','MISSING:Why us?','old-run','2026-12-22T09:01:46.209193+00:00');
INSERT INTO "pipeline_postings" VALUES('{"company":"jobs.example.test/no?","title":"apply-key","location":{"country_code":null,"region":null,"city":"apply-key"}}',NULL,'skipped','hard_visa','old-run','2026-12-22T09:01:46.213116+00:00');
CREATE TABLE posting_outcomes (
  id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, posting_key TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK (outcome IN ('applied','parked','failed','skipped')),
  reason TEXT, detail TEXT, extractor_version TEXT, matcher_version TEXT, catalog_rev TEXT, profile_rev TEXT,
  documents_json TEXT, artifact_dir TEXT, created_at TEXT NOT NULL,
  UNIQUE (run_id, posting_key, outcome));
INSERT INTO "posting_outcomes" VALUES(1,'old-run','{"company":"jobs.example.test/done?","title":"apply-key","location":{"country_code":null,"region":null,"city":"apply-key"}}','applied',NULL,NULL,NULL,NULL,NULL,NULL,'[]','abc','2026-12-22T09:01:46.205579+00:00');
INSERT INTO "posting_outcomes" VALUES(2,'old-run','{"company":"jobs.example.test/waiting?","title":"apply-key","location":{"country_code":null,"region":null,"city":"apply-key"}}','parked','MISSING:Why us?',NULL,NULL,NULL,NULL,NULL,'[]','abc','2026-12-22T09:01:46.209193+00:00');
INSERT INTO "posting_outcomes" VALUES(3,'old-run','{"company":"jobs.example.test/no?","title":"apply-key","location":{"country_code":null,"region":null,"city":"apply-key"}}','skipped','hard_visa',NULL,NULL,NULL,NULL,NULL,'[]','abc','2026-12-22T09:01:46.213116+00:00');
CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL);
INSERT INTO "schema_migrations" VALUES(1,'0001_stage1_candidate_intake.sql','2026-12-22T09:01:46.081532+00:00');
INSERT INTO "schema_migrations" VALUES(2,'0002_stage2_skill_catalog.sql','2026-12-22T09:01:46.081923+00:00');
INSERT INTO "schema_migrations" VALUES(3,'0003_stage3_job_search.sql','2026-12-22T09:01:46.082759+00:00');
INSERT INTO "schema_migrations" VALUES(4,'0004_stage11_pipeline.sql','2026-12-22T09:01:46.083134+00:00');
INSERT INTO "schema_migrations" VALUES(5,'0005_job_model_cache.sql','2026-12-22T09:01:46.083393+00:00');
INSERT INTO "schema_migrations" VALUES(6,'0006_posting_outcomes.sql','2026-12-22T09:01:46.083669+00:00');
INSERT INTO "schema_migrations" VALUES(7,'0007_board_catalog.sql','2026-12-22T09:01:46.083953+00:00');
CREATE TABLE skill_relations (
    source_skill_id TEXT NOT NULL REFERENCES skills(skill_id) ON DELETE CASCADE,
    target_skill_id TEXT NOT NULL REFERENCES skills(skill_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL CHECK (relation_type IN ('equivalent_to', 'implies', 'related_to')),
    source TEXT NOT NULL CHECK (source IN ('seed', 'human', 'llm_validated')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_skill_id, target_skill_id, relation_type),
    CHECK (source_skill_id <> target_skill_id)
);
INSERT INTO "skill_relations" VALUES('sk-fastapi','sk-py','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-sqlite','sk-sql','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-pg','sk-sql','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-sqlite','sk-pg','related_to','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-tsql','sk-sql','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-sql-server','sk-sql','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-ssms','sk-sql-server','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-xunit','sk-unit-testing','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-mstest','sk-unit-testing','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-pytest','sk-unit-testing','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-junit','sk-unit-testing','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-github-actions','sk-cicd','implies','seed','2026-12-22T09:01:46.163936+00:00');
INSERT INTO "skill_relations" VALUES('sk-azure-sql','sk-sql-server','related_to','seed','2026-12-22T09:01:46.163936+00:00');
CREATE TABLE skills (
    skill_id TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
INSERT INTO "skills" VALUES('sk-ml','Machine Learning','machine learning','["ML"]','2026-12-22T09:01:46.090635+00:00','2026-12-22T09:01:46.090635+00:00');
INSERT INTO "skills" VALUES('sk-py','Python','python','[]','2026-12-22T09:01:46.093119+00:00','2026-12-22T09:01:46.093119+00:00');
INSERT INTO "skills" VALUES('sk-fastapi','FastAPI','fastapi','[]','2026-12-22T09:01:46.095964+00:00','2026-12-22T09:01:46.095964+00:00');
INSERT INTO "skills" VALUES('sk-web-api','Backend Web APIs','backend web apis','[]','2026-12-22T09:01:46.098455+00:00','2026-12-22T09:01:46.098455+00:00');
INSERT INTO "skills" VALUES('sk-sql','SQL','sql','[]','2026-12-22T09:01:46.100990+00:00','2026-12-22T09:01:46.100990+00:00');
INSERT INTO "skills" VALUES('sk-sqlite','SQLite','sqlite','[]','2026-12-22T09:01:46.103631+00:00','2026-12-22T09:01:46.103631+00:00');
INSERT INTO "skills" VALUES('sk-pg','PostgreSQL','postgresql','["Postgres"]','2026-12-22T09:01:46.107407+00:00','2026-12-22T09:01:46.107407+00:00');
INSERT INTO "skills" VALUES('sk-docker','Docker','docker','[]','2026-12-22T09:01:46.111411+00:00','2026-12-22T09:01:46.111411+00:00');
INSERT INTO "skills" VALUES('sk-sql-server','SQL Server','sql server','["MS SQL", "Microsoft SQL Server", "MSSQL"]','2026-12-22T09:01:46.115955+00:00','2026-12-22T09:01:46.115955+00:00');
INSERT INTO "skills" VALUES('sk-tsql','T-SQL','t-sql','["TSQL", "Transact-SQL"]','2026-12-22T09:01:46.120746+00:00','2026-12-22T09:01:46.120746+00:00');
INSERT INTO "skills" VALUES('sk-ssms','SSMS','ssms','["SQL Server Management Studio"]','2026-12-22T09:01:46.123356+00:00','2026-12-22T09:01:46.123356+00:00');
INSERT INTO "skills" VALUES('sk-azure-sql','Azure SQL','azure sql','["Azure SQL Database"]','2026-12-22T09:01:46.129008+00:00','2026-12-22T09:01:46.129008+00:00');
INSERT INTO "skills" VALUES('sk-unit-testing','unit testing','unit testing','["unit tests"]','2026-12-22T09:01:46.133324+00:00','2026-12-22T09:01:46.133324+00:00');
INSERT INTO "skills" VALUES('sk-xunit','xUnit','xunit','[]','2026-12-22T09:01:46.137604+00:00','2026-12-22T09:01:46.137604+00:00');
INSERT INTO "skills" VALUES('sk-mstest','MSTest','mstest','[]','2026-12-22T09:01:46.145161+00:00','2026-12-22T09:01:46.145161+00:00');
INSERT INTO "skills" VALUES('sk-pytest','pytest','pytest','[]','2026-12-22T09:01:46.147865+00:00','2026-12-22T09:01:46.147865+00:00');
INSERT INTO "skills" VALUES('sk-junit','JUnit','junit','[]','2026-12-22T09:01:46.149641+00:00','2026-12-22T09:01:46.149641+00:00');
INSERT INTO "skills" VALUES('sk-tdd','TDD','tdd','["test-driven development"]','2026-12-22T09:01:46.153540+00:00','2026-12-22T09:01:46.153540+00:00');
INSERT INTO "skills" VALUES('sk-html','HTML','html','["HTML5"]','2026-12-22T09:01:46.156496+00:00','2026-12-22T09:01:46.156496+00:00');
INSERT INTO "skills" VALUES('sk-cicd','CI/CD','ci/cd','["CI/CD pipelines"]','2026-12-22T09:01:46.158602+00:00','2026-12-22T09:01:46.158602+00:00');
INSERT INTO "skills" VALUES('sk-github-actions','GitHub Actions','github actions','[]','2026-12-22T09:01:46.160729+00:00','2026-12-22T09:01:46.160729+00:00');
INSERT INTO "skills" VALUES('sk-rest','REST','rest','["REST APIs", "RESTful APIs"]','2026-12-22T09:01:46.162571+00:00','2026-12-22T09:01:46.162571+00:00');
CREATE TABLE submit_attempts (idem_key TEXT PRIMARY KEY, run_id TEXT NOT NULL, posting_key TEXT NOT NULL, reserved_at TEXT NOT NULL);
CREATE UNIQUE INDEX uq_candidates_single_active ON candidates(is_active) WHERE is_active = 1;
CREATE INDEX ix_skill_relations_target ON skill_relations(target_skill_id);
CREATE INDEX ix_job_preferences_candidate ON job_preferences(candidate_id);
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
CREATE INDEX ix_job_aliases_job ON job_aliases(job_id);
CREATE UNIQUE INDEX uq_job_search_runs_current ON job_search_runs(preferences_id) WHERE is_current = 1;
CREATE TRIGGER pipeline_postings_insert_only BEFORE UPDATE ON pipeline_postings
BEGIN
    SELECT RAISE(ABORT, 'pipeline history is insert-only');
END;
CREATE TRIGGER pipeline_postings_no_delete BEFORE DELETE ON pipeline_postings
BEGIN
    SELECT RAISE(ABORT, 'pipeline history is insert-only');
END;
CREATE INDEX ix_posting_outcomes_key ON posting_outcomes (posting_key, id);
COMMIT;
