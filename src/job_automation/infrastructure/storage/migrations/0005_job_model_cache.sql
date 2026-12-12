CREATE TABLE job_model_cache (
    jd_sha256 TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (jd_sha256, prompt_version)
);
