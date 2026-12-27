from decimal import Decimal

import asyncpg

from shared.keys import hash_key, new_key
from shared.settings import settings
from shared.teams import add_team


async def start_demo_team(db: asyncpg.Pool) -> str:
    """Creates the demo team if it is missing, and returns a new key for it.

    The key lives only in memory. Only its hash is saved, so an old key cannot be read back.
    """
    async with db.acquire() as connection, connection.transaction():
        # Two gateways that start together would otherwise both try to create the team.
        await connection.execute("SELECT pg_advisory_xact_lock(hashtext('demo team'))")
        team_id = await connection.fetchval(
            "SELECT id FROM teams WHERE name = $1", settings.demo_team
        )
        if team_id is None:
            return await add_team(
                connection,
                settings.demo_team,
                rpm=settings.demo_rpm,
                budget_inr=Decimal(settings.demo_budget_inr),
            )
        key = new_key()
        await connection.execute("DELETE FROM api_keys WHERE team_id = $1", team_id)
        await connection.execute(
            "INSERT INTO api_keys (team_id, key_hash, rpm) VALUES ($1, $2, $3)",
            team_id, hash_key(key), settings.demo_rpm,
        )
        return key
