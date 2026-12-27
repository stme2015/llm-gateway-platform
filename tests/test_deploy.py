import asyncio
import sys
import time
import uuid
from urllib.parse import urlsplit

import asyncpg
import pytest
from redis.exceptions import ConnectionError, TimeoutError

from scripts.migrate import FOLDER, migrate
from scripts.start import programs, run
from shared.db import database_url
from shared.redis_client import connect_redis
from shared.settings import settings


@pytest.fixture
def empty_database():
    """A new database for one test, so the real one is never touched."""
    name = f"test_{uuid.uuid4().hex}"

    async def admin(command):
        db = await asyncpg.connect(database_url())
        await db.execute(command)
        await db.close()

    asyncio.run(admin(f"CREATE DATABASE {name}"))
    yield urlsplit(database_url())._replace(path=f"/{name}").geturl()
    asyncio.run(admin(f"DROP DATABASE {name} WITH (FORCE)"))


def query(url, sql):
    async def read():
        db = await asyncpg.connect(url)
        try:
            return await db.fetchval(sql)
        finally:
            await db.close()

    return asyncio.run(read())


ALL_FILES = sorted(f.name for f in FOLDER.glob("*.sql"))


def test_files_run_once_and_in_order(empty_database):
    assert asyncio.run(migrate(empty_database)) == ALL_FILES
    assert asyncio.run(migrate(empty_database)) == []
    assert query(empty_database, "SELECT count(*) FROM teams") == 0


def test_database_that_was_filled_by_hand_keeps_its_data(empty_database):
    async def by_hand():
        db = await asyncpg.connect(empty_database)
        for name in ("001_teams.sql", "002_team_policy.sql", "003_limits.sql"):
            await db.execute((FOLDER / name).read_text(encoding="utf-8"))
        await db.execute("INSERT INTO teams (name, budget_inr) VALUES ('old team', 7)")
        await db.close()

    asyncio.run(by_hand())
    assert asyncio.run(migrate(empty_database)) == ALL_FILES
    assert query(empty_database, "SELECT budget_inr FROM teams WHERE name = 'old team'") == 7


def test_two_copies_at_once_run_each_file_once(empty_database, tmp_path):
    # This file fails if it runs twice, and is slow enough for the two copies to meet.
    (tmp_path / "001_a.sql").write_text("CREATE TABLE a (x INT); SELECT pg_sleep(0.3);")

    async def both():
        return await asyncio.gather(*(migrate(empty_database, tmp_path) for _ in range(2)))

    assert sorted(asyncio.run(both())) == [[], ["001_a.sql"]]


def test_broken_file_leaves_nothing_behind(empty_database, tmp_path):
    (tmp_path / "001_good.sql").write_text("CREATE TABLE good (x INT);")
    broken = tmp_path / "002_broken.sql"
    broken.write_text("CREATE TABLE half (x INT); SELECT no_such_thing;")
    with pytest.raises(asyncpg.PostgresError):
        asyncio.run(migrate(empty_database, tmp_path))
    assert query(empty_database, "SELECT to_regclass('good')::text") == "good"
    assert query(empty_database, "SELECT to_regclass('half')::text") is None

    broken.write_text("CREATE TABLE half (x INT);")
    assert asyncio.run(migrate(empty_database, tmp_path)) == ["002_broken.sql"]


def test_neon_address_loses_only_channel_binding(monkeypatch):
    neon = "postgresql://me:p%40ss@host.neon.tech/db?sslmode=require&channel_binding=require"
    monkeypatch.setattr(settings, "database_url", neon)
    assert database_url() == "postgresql://me:p%40ss@host.neon.tech/db?sslmode=require"
    monkeypatch.setattr(settings, "database_url", "postgresql://a:b@127.0.0.1:5432/c")
    assert database_url() == "postgresql://a:b@127.0.0.1:5432/c"


def test_when_one_program_stops_all_stop():
    forever = [sys.executable, "-c", "import time; time.sleep(60)"]
    short = [sys.executable, "-c", "pass"]
    start = time.monotonic()
    assert run([forever, short]) == 1
    assert time.monotonic() - start < 10


def test_gateway_uses_the_given_port_and_one_process():
    [command] = programs("12345")
    assert command[command.index("--port") + 1] == "12345"
    assert command[command.index("--workers") + 1] == "1"
    assert command[command.index("--host") + 1] == "0.0.0.0"


def ping_a_broken_redis(monkeypatch, on_connect):
    """Returns how many connections were opened, and the error."""
    monkeypatch.setattr(settings, "redis_timeout_seconds", 0.2)
    opened = []

    async def handle(reader, writer):
        opened.append(1)
        await on_connect(reader)
        writer.close()

    async def test():
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(settings, "redis_url", f"redis://127.0.0.1:{port}")
        connection = connect_redis()
        try:
            await connection.ping()
        except (ConnectionError, TimeoutError) as e:
            return len(opened), type(e)
        finally:
            await connection.aclose()
            server.close()

    return asyncio.run(test())


def test_silent_redis_is_not_asked_again(monkeypatch):
    opened, error = ping_a_broken_redis(monkeypatch, lambda reader: asyncio.sleep(1))
    assert (opened, error) == (1, TimeoutError)


def test_closed_redis_connection_is_retried_once(monkeypatch):
    opened, error = ping_a_broken_redis(monkeypatch, lambda reader: reader.read(1))
    assert opened == 2 and issubclass(error, ConnectionError)


def test_redis_timeouts_are_three_seconds():
    fields = type(settings).model_fields
    assert fields["redis_connect_timeout_seconds"].default == 3
    assert fields["redis_timeout_seconds"].default == 3
