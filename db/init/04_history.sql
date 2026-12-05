-- Conversations and query history. Idempotent: also executed by the app at startup (app/history.py),
-- so existing databases get these tables without being rebuilt.
-- Own schema on purpose: the read-only role has no access to it and it is not part of the business schema.
-- Result rows are deliberately NOT stored (they may contain personal data and would bloat the table).
CREATE SCHEMA IF NOT EXISTS analyst;

CREATE TABLE IF NOT EXISTS analyst.conversations (
    conversation_id  UUID PRIMARY KEY,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS analyst.query_history (
    id                   BIGSERIAL PRIMARY KEY,
    conversation_id      UUID NOT NULL REFERENCES analyst.conversations(conversation_id) ON DELETE CASCADE,
    turn                 INT NOT NULL,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    question             TEXT NOT NULL,
    standalone_question  TEXT,
    mode                 TEXT NOT NULL,
    status               TEXT NOT NULL,
    generated_sql        TEXT,
    row_count            INT,
    answer               TEXT,
    error                TEXT,
    attempts             INT,
    input_tokens         INT,
    output_tokens        INT,
    latency_ms           DOUBLE PRECISION,
    retrieved_tables     TEXT[],
    UNIQUE (conversation_id, turn)
);
CREATE INDEX IF NOT EXISTS query_history_created_idx ON analyst.query_history (created_at DESC);
