import asyncio
import random
import uuid
from urllib.parse import urlsplit

import asyncpg
import pytest
import redis
from fastapi.testclient import TestClient

from gateway import main
from scripts.migrate import migrate
from shared.db import database_url
from shared.settings import settings
from tests import fakes


@pytest.fixture(autouse=True)
def test_settings(monkeypatch):
    monkeypatch.setattr(settings, "retry_wait_seconds", 0.01)
    # Many tests repeat one question and expect the AI to get it each time.
    monkeypatch.setattr(settings, "cache", False)
    # Fake answers must never reach the real traces.
    monkeypatch.setattr(settings, "trace_stream", f"test-{uuid.uuid4()}")


@pytest.fixture
def empty_database():
    """A new database for one test, so the real one is never touched."""
    name = f"test_{uuid.uuid4().hex}"
    # Read once, because a test may point the settings to its own database.
    main_url = database_url()

    async def admin(command):
        db = await asyncpg.connect(main_url)
        await db.execute(command)
        await db.close()

    asyncio.run(admin(f"CREATE DATABASE {name}"))
    yield urlsplit(main_url)._replace(path=f"/{name}").geturl()
    asyncio.run(admin(f"DROP DATABASE {name} WITH (FORCE)"))


@pytest.fixture
def gateway(monkeypatch, request):
    if "own_database" not in request.fixturenames:
        # A new demo key would break a gateway that runs on this computer.
        async def no_demo_team(_):
            return "no demo team"

        monkeypatch.setattr(main, "start_demo_team", no_demo_team)
    monkeypatch.setattr(main, "ready_providers", lambda: fakes.ALL)
    stream = settings.trace_stream
    with TestClient(main.app) as client:
        yield client
    redis.from_url(settings.redis_url).delete(stream)


@pytest.fixture
def own_database(empty_database, monkeypatch):
    """The gateway and the worker use a new database with all tables."""
    asyncio.run(migrate(empty_database))

    async def use_own_numbers():
        # Redis counts by team and key number, so these must differ from the real ones.
        first = random.randrange(10**12, 10**15)
        db = await asyncpg.connect(empty_database)
        for table in ("teams", "api_keys"):
            await db.execute(f"ALTER TABLE {table} ALTER COLUMN id RESTART WITH {first}")
        await db.close()

    asyncio.run(use_own_numbers())
    monkeypatch.setattr(settings, "database_url", empty_database)
