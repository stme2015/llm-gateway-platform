import argparse
import asyncio
from decimal import Decimal

import asyncpg

from gateway.routing import POLICIES
from shared.settings import settings
from shared.teams import add_team


async def create_team(name: str, policy: str = "best_quality", **limits) -> str:
    db = await asyncpg.connect(settings.database_url)
    try:
        return await add_team(db, name, policy, **limits)
    finally:
        await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Creates a team and prints its key once.")
    parser.add_argument("name")
    parser.add_argument("policy", nargs="?", choices=POLICIES, default="best_quality")
    parser.add_argument("--rpm", type=int, default=60, help="requests per minute, at least 1")
    parser.add_argument("--token-budget", type=int, help="per month; leave out for no limit")
    parser.add_argument("--budget-inr", type=Decimal, help="per month; leave out for no limit")
    args = parser.parse_args()
    if args.rpm < 1:
        parser.error("--rpm must be at least 1")
    print(asyncio.run(create_team(**vars(args))))
