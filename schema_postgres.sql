-- CORE 본 개발용 PostgreSQL 스키마 (PoC SQLite poc1_messages.db + liff_reports.db 와 동일 구조)
-- 적용 예: psql "$DATABASE_URL" -f schema_postgres.sql

CREATE TABLE IF NOT EXISTS messages (
    id BIGSERIAL PRIMARY KEY,
    webhook_event_id TEXT NOT NULL UNIQUE,
    group_id TEXT,
    user_id TEXT,
    message_id TEXT,
    text TEXT NOT NULL,
    ts BIGINT NOT NULL,
    is_redelivery SMALLINT NOT NULL DEFAULT 0,
    quoted_message_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_messages_group_ts ON messages (group_id, ts, id);
CREATE INDEX IF NOT EXISTS idx_messages_user_group ON messages (user_id, group_id, ts);
CREATE INDEX IF NOT EXISTS idx_messages_message_id ON messages (message_id);

CREATE TABLE IF NOT EXISTS liff_users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS card_opens (
    user_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    persona TEXT NOT NULL,
    opened_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (user_id, group_id, persona)
);

CREATE TABLE IF NOT EXISTS webgpu_reports (
    id BIGSERIAL PRIMARY KEY,
    received_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    data JSONB NOT NULL
);
