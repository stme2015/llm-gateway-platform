from decimal import Decimal

from shared.keys import hash_key, new_key


CACHE_FIELDS = ("cache_on", "cache_cutoff", "cache_ttl_hours")


async def add_team(
    db,
    name: str,
    policy: str = "best_quality",
    rpm: int = 60,
    token_budget: int | None = None,
    budget_inr: Decimal | None = None,
    blocked_topics: list[str] | None = None,
    **cache,
) -> str:
    """Creates a team with one key and returns the key. A budget of None means no limit.

    "cache" may hold some of CACHE_FIELDS. The others get the default of the table.
    """
    key = new_key()
    async with db.transaction():
        team_id = await db.fetchval(
            "INSERT INTO teams (name, policy, token_budget, budget_inr, blocked_topics)"
            " VALUES ($1, $2, $3, $4, $5) RETURNING id",
            name,
            policy,
            token_budget,
            budget_inr,
            blocked_topics or [],
        )
        for name in CACHE_FIELDS:
            if name in cache:
                await db.execute(
                    f"UPDATE teams SET {name} = $1 WHERE id = $2", cache[name], team_id
                )
        await db.execute(
            "INSERT INTO api_keys (team_id, key_hash, rpm) VALUES ($1, $2, $3)",
            team_id,
            hash_key(key),
            rpm,
        )
    return key
