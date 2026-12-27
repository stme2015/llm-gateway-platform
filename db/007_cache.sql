CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE teams
    ADD COLUMN IF NOT EXISTS cache_on BOOLEAN NOT NULL DEFAULT true,
    -- Similarity from 0 to 1. The default was chosen with scripts/score_cache.py.
    ADD COLUMN IF NOT EXISTS cache_cutoff DOUBLE PRECISION NOT NULL DEFAULT 0.94
        CHECK (cache_cutoff BETWEEN 0 AND 1),
    ADD COLUMN IF NOT EXISTS cache_ttl_hours INT NOT NULL DEFAULT 24
        CHECK (cache_ttl_hours BETWEEN 1 AND 720);

-- group_key is a hash of all that can change an answer, except the question. No vector index:
-- one group is small, and an index together with a filter can miss rows.
CREATE TABLE IF NOT EXISTS cached_answers (
    team_id        BIGINT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    group_key      TEXT NOT NULL,
    question_hash  TEXT NOT NULL,
    question       TEXT NOT NULL,
    -- Empty if no vector could be made. The same words are still found.
    vector         vector(768),
    answer         TEXT NOT NULL,
    provider       TEXT NOT NULL,
    model          TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (team_id, group_key, question_hash)
);
