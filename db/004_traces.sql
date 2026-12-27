CREATE TABLE IF NOT EXISTS traces (
    number          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id              TEXT NOT NULL UNIQUE,
    created_at      TIMESTAMPTZ NOT NULL,
    team_id         BIGINT NOT NULL,
    team            TEXT NOT NULL,
    policy          TEXT,
    provider        TEXT,
    model           TEXT,
    tries           JSONB NOT NULL,
    input_tokens    BIGINT NOT NULL,
    output_tokens   BIGINT NOT NULL,
    -- Millionths of a rupee, as in the budgets.
    cost_micro_inr  BIGINT NOT NULL,
    total_ms        DOUBLE PRECISION NOT NULL,
    overhead_ms     DOUBLE PRECISION NOT NULL,
    overhead_parts  JSONB NOT NULL,
    -- Empty means the cache was not used.
    cache_hit       BOOLEAN,
    -- Empty means no AI answered.
    fallback        BOOLEAN,
    stream          BOOLEAN NOT NULL,
    status          INT NOT NULL,
    error           TEXT,
    hidden          INT NOT NULL,
    session         TEXT,
    question        TEXT,
    answer          TEXT
);
CREATE INDEX IF NOT EXISTS traces_created_at ON traces (created_at);
CREATE INDEX IF NOT EXISTS traces_session ON traces (session) WHERE session IS NOT NULL;

CREATE TABLE IF NOT EXISTS dropped_traces (
    id          TEXT PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL,
    count       BIGINT NOT NULL
);
