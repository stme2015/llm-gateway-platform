import time

import asyncpg

from shared.keys import hash_key
from shared.settings import settings


class Teams:
    """Finds the team of a key, and remembers it for a few seconds."""

    def __init__(self, db: asyncpg.Pool, clock=time.monotonic):
        self.db = db
        self.clock = clock
        self.saved = {}

    async def find(self, authorization: str) -> asyncpg.Record | None:
        scheme, _, key = authorization.partition(" ")
        if scheme.lower() != "bearer" or not key:
            return None
        key_hash = hash_key(key.strip())
        team, until = self.saved.get(key_hash, (None, 0))
        if team is not None and self.clock() < until:
            return team

        team = await self.db.fetchrow(
            "SELECT t.id, t.name, t.policy, t.token_budget, t.budget_inr, t.blocked_topics,"
            " t.cache_on, t.cache_cutoff, t.cache_ttl_hours,"
            " k.id AS key_id, k.rpm FROM api_keys k JOIN teams t ON t.id = k.team_id WHERE k.key_hash = $1",
            key_hash,
        )
        # Wrong keys are not saved, or a stranger could fill the memory with them.
        if team is None:
            self.saved.pop(key_hash, None)
        else:
            self.saved[key_hash] = (team, self.clock() + settings.team_memory_seconds)
        return team
