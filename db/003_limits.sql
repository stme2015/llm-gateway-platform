-- An empty budget means no limit. Zero means nothing is allowed.
ALTER TABLE teams
    ADD COLUMN IF NOT EXISTS token_budget BIGINT CHECK (token_budget >= 0),
    ADD COLUMN IF NOT EXISTS budget_inr NUMERIC(14, 6) CHECK (budget_inr >= 0),
    ADD COLUMN IF NOT EXISTS blocked_topics TEXT[] NOT NULL DEFAULT '{}';

ALTER TABLE api_keys
    ADD COLUMN IF NOT EXISTS rpm INT NOT NULL DEFAULT 60 CHECK (rpm >= 1);
