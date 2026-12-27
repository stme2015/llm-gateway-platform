"""Runs the SQL files in db/ that this database has not run yet."""

import asyncio
from pathlib import Path

import asyncpg

from shared.db import database_url

FOLDER = Path(__file__).parent.parent / "db"
LOCK_NUMBER = 20261227


async def migrate(url: str, folder: Path = FOLDER) -> list[str]:
    """Returns the names of the files it ran."""
    db = await asyncpg.connect(url)
    try:
        # A second copy waits here. The lock ends when the connection closes.
        await db.execute(f"SELECT pg_advisory_lock({LOCK_NUMBER})")
        await db.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations"
            " (name TEXT PRIMARY KEY, ran_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        done = {row["name"] for row in await db.fetch("SELECT name FROM schema_migrations")}
        new = [f for f in sorted(folder.glob("*.sql")) if f.name not in done]
        for file in new:
            # If a file fails, its transaction undoes everything the file did.
            async with db.transaction():
                await db.execute(file.read_text(encoding="utf-8"))
                await db.execute("INSERT INTO schema_migrations (name) VALUES ($1)", file.name)
        return [f.name for f in new]
    finally:
        await db.close()


if __name__ == "__main__":
    names = asyncio.run(migrate(database_url()))
    print(f"Database files run: {', '.join(names) or 'none, all were done before'}")
