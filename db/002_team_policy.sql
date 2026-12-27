ALTER TABLE teams
    ADD COLUMN IF NOT EXISTS policy TEXT NOT NULL DEFAULT 'best_quality'
    CHECK (policy IN ('best_quality', 'cheapest', 'fastest'));
