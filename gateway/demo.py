from decimal import Decimal

import asyncpg

from shared.keys import hash_key, new_key
from shared.settings import settings
from shared.teams import add_team


async def new_team_key(db: asyncpg.Pool, name: str, rpm: int, budget_inr: int) -> str:
    """Creates the team if it is missing, and gives it a new key instead of its old one.

    Only the hash of a key is saved, so an old key cannot be read back.
    """
    async with db.acquire() as connection, connection.transaction():
        # Two programs that start together would otherwise both try to create the team.
        await connection.execute("SELECT pg_advisory_xact_lock(hashtext('own teams'))")
        team_id = await connection.fetchval("SELECT id FROM teams WHERE name = $1", name)
        if team_id is None:
            return await add_team(connection, name, rpm=rpm, budget_inr=Decimal(budget_inr))
        key = new_key()
        # The limit may have been changed since the team was made.
        old = await connection.fetchval(
            "DELETE FROM api_keys WHERE team_id = $1 RETURNING rpm", team_id
        )
        await connection.execute(
            "INSERT INTO api_keys (team_id, key_hash, rpm) VALUES ($1, $2, $3)",
            team_id, hash_key(key), old or rpm,
        )
        return key


async def start_demo_team(db: asyncpg.Pool) -> str:
    """The key lives only in the memory of this gateway."""
    return await new_team_key(
        db, settings.demo_team, settings.demo_rpm, settings.demo_budget_inr
    )
