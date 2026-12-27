import asyncio

from gateway.teams import Teams
from shared.keys import hash_key
from shared.settings import settings


class FakeDatabase:
    def __init__(self, teams):
        self.teams = teams
        self.reads = 0

    async def fetchrow(self, query, key_hash):
        self.reads += 1
        return self.teams.get(key_hash)


def test_team_is_remembered_for_ten_seconds():
    assert settings.team_memory_seconds == 10
    now = [100.0]
    db = FakeDatabase({hash_key("good"): "old details"})
    teams = Teams(db, clock=lambda: now[0])

    def find():
        return asyncio.run(teams.find("Bearer good"))

    assert find() == find() == "old details" and db.reads == 1

    db.teams[hash_key("good")] = "new details"
    now[0] += 9.9
    assert find() == "old details"
    now[0] += 0.2
    assert find() == "new details" and db.reads == 2

    db.teams.clear()
    now[0] += 10.1
    assert find() is None


def test_wrong_keys_are_not_remembered():
    db = FakeDatabase({})
    teams = Teams(db)
    for _ in range(2):
        assert asyncio.run(teams.find("Bearer bad")) is None
    assert db.reads == 2 and teams.saved == {}
