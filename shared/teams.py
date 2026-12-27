from decimal import Decimal

from shared.keys import hash_key, new_key


async def add_team(
    db,
    name: str,
    policy: str = "best_quality",
    rpm: int = 60,
    token_budget: int | None = None,
    budget_inr: Decimal | None = None,
    blocked_topics: list[str] | None = None,
) -> str:
    """Creates a team with one key and returns the key. A budget of None means no limit."""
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
        await db.execute(
            "INSERT INTO api_keys (team_id, key_hash, rpm) VALUES ($1, $2, $3)",
            team_id,
            hash_key(key),
            rpm,
        )
    return key
