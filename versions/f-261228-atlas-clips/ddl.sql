-- PostgreSQL 17 首次部署基线，需在独立空库执行。重复执行会回滚，禁止覆盖已有表。

BEGIN;

CREATE TABLE atlas_accounts (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(100) NOT NULL,
    name VARCHAR(120) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    role VARCHAR(24) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (username)
);

CREATE TABLE atlas_audit (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    action VARCHAR(160) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    detail JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_atlas_audit_shop_id ON atlas_audit (shop_id);

CREATE TABLE atlas_login_rate (
    key VARCHAR(64) NOT NULL,
    hits INTEGER NOT NULL,
    until BIGINT NOT NULL,
    PRIMARY KEY (key)
);

CREATE INDEX ix_atlas_login_rate_until ON atlas_login_rate (until);

CREATE TABLE clip_jobs (
    id VARCHAR(32) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    creator VARCHAR(128) NOT NULL,
    request_id VARCHAR(96) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    audio_hash VARCHAR(64) NOT NULL,
    title VARCHAR(120) NOT NULL,
    product_id VARCHAR(80) NOT NULL,
    template VARCHAR(16) NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    status VARCHAR(16) NOT NULL,
    stage VARCHAR(80) NOT NULL,
    progress INTEGER NOT NULL,
    error VARCHAR(400),
    attempts INTEGER NOT NULL,
    sequence INTEGER NOT NULL,
    lease VARCHAR(32),
    lease_until DOUBLE PRECISION NOT NULL,
    sample BOOLEAN NOT NULL,
    original_bytes BIGINT NOT NULL,
    audio_bytes BIGINT NOT NULL,
    duration DOUBLE PRECISION NOT NULL,
    asr_mode VARCHAR(16) NOT NULL,
    analysis_mode VARCHAR(16) NOT NULL,
    metrics JSON NOT NULL,
    server_metrics JSON NOT NULL,
    subtitles JSON NOT NULL,
    transcript JSON NOT NULL,
    waveform JSON NOT NULL,
    clips JSON NOT NULL,
    clip_count INTEGER NOT NULL,
    feedback_id VARCHAR(200),
    provenance JSON NOT NULL,
    feedback_status VARCHAR(16) NOT NULL,
    feedback_attempts INTEGER NOT NULL,
    feedback_after DOUBLE PRECISION NOT NULL,
    feedback_token VARCHAR(32),
    feedback_error VARCHAR(240),
    PRIMARY KEY (id),
    UNIQUE (shop_id, request_id)
);

CREATE INDEX ix_clips_feedback_queue ON clip_jobs (feedback_status, feedback_after);

CREATE INDEX ix_clips_history ON clip_jobs (shop_id, created_at);

CREATE INDEX ix_clips_queue ON clip_jobs (status, lease_until, created_at);

CREATE TABLE atlas_sessions (
    digest VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    expires BIGINT NOT NULL,
    PRIMARY KEY (digest),
    FOREIGN KEY(user_id) REFERENCES atlas_accounts (id) ON DELETE CASCADE
);

CREATE INDEX ix_atlas_sessions_user_id ON atlas_sessions (user_id);

CREATE INDEX ix_atlas_sessions_expires ON atlas_sessions (expires);

CREATE TABLE clip_audio (
    shop_id VARCHAR(100) NOT NULL,
    job_id VARCHAR(32) NOT NULL,
    part INTEGER NOT NULL,
    content BYTEA NOT NULL,
    PRIMARY KEY (shop_id, job_id, part),
    FOREIGN KEY(job_id) REFERENCES clip_jobs (id) ON DELETE CASCADE
);

CREATE TABLE clip_events (
    shop_id VARCHAR(100) NOT NULL,
    job_id VARCHAR(32) NOT NULL,
    number INTEGER NOT NULL,
    status VARCHAR(16) NOT NULL,
    stage VARCHAR(80) NOT NULL,
    progress INTEGER NOT NULL,
    message VARCHAR(400) NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (shop_id, job_id, number),
    FOREIGN KEY(job_id) REFERENCES clip_jobs (id) ON DELETE CASCADE
);

CREATE TABLE clip_checkpoints (
    shop_id VARCHAR(100) NOT NULL,
    job_id VARCHAR(32) NOT NULL,
    key VARCHAR(96) NOT NULL,
    result JSON NOT NULL,
    PRIMARY KEY (shop_id, job_id, key),
    FOREIGN KEY(job_id) REFERENCES clip_jobs (id) ON DELETE CASCADE
);

CREATE TABLE clip_deliveries (
    shop_id VARCHAR(100) NOT NULL,
    job_id VARCHAR(32) NOT NULL,
    key VARCHAR(96) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    token VARCHAR(32) NOT NULL,
    expires DOUBLE PRECISION NOT NULL,
    remote_id VARCHAR(200),
    error VARCHAR(200),
    PRIMARY KEY (shop_id, job_id, key),
    FOREIGN KEY(job_id) REFERENCES clip_jobs (id) ON DELETE CASCADE
);

COMMIT;
