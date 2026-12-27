import asyncio
import json
import uuid

import asyncpg
import pytest

from gateway.traces import Trace
from shared.db import database_url
from shared.redis_client import connect_redis
from shared.settings import settings
from worker import main as worker


def trace_data(**changes):
    data = Trace(uuid.uuid4().hex, team_id=1, team="t", status=200, question="hi").as_data()
    return {**data, **changes}


def with_stream(test):
    """Runs a test with Redis and removes its stream afterwards."""

    async def run():
        connection = connect_redis()

        async def add(data, name="trace"):
            text = data if isinstance(data, str) else json.dumps(data)
            await connection.xadd(settings.trace_stream, {name: text})

        try:
            return await test(connection, add)
        finally:
            await connection.delete(settings.trace_stream)
            await connection.aclose()

    return asyncio.run(run())


async def fetch(sql):
    db = await asyncpg.connect(database_url())
    try:
        return await db.fetch(sql)
    finally:
        await db.close()


def test_a_trace_is_saved_once_and_removed(own_database):
    async def test(connection, add):
        data = trace_data()
        await add(data)
        await add(data)
        assert await worker.move_batch(connection) == 2
        assert await connection.xlen(settings.trace_stream) == 0
        assert [r["id"] for r in await fetch("SELECT id FROM traces")] == [data["id"]]
        # The same trace can also come back in a later batch.
        await add(data)
        await worker.move_batch(connection)
        assert len(await fetch("SELECT id FROM traces")) == 1

    with_stream(test)


def test_nothing_is_removed_when_postgres_is_down(own_database, monkeypatch):
    async def test(connection, add):
        await add(trace_data())
        good = settings.database_url
        monkeypatch.setattr(settings, "database_url", "postgresql://x:x@127.0.0.1:1/x")
        with pytest.raises(OSError):
            await worker.move_batch(connection)
        assert await connection.xlen(settings.trace_stream) == 1
        monkeypatch.setattr(settings, "database_url", good)
        await worker.move_batch(connection)
        assert len(await fetch("SELECT id FROM traces")) == 1

    with_stream(test)


def test_the_worker_goes_on_after_a_problem(own_database, monkeypatch):
    monkeypatch.setattr(settings, "worker_seconds", 0.05)
    good = settings.database_url
    monkeypatch.setattr(settings, "database_url", "postgresql://x:x@127.0.0.1:1/x")

    async def test(connection, add):
        await add(trace_data())
        task = asyncio.create_task(worker.run())
        await asyncio.sleep(0.5)
        assert not task.done()
        monkeypatch.setattr(settings, "database_url", good)
        async with asyncio.timeout(10):
            while await connection.xlen(settings.trace_stream):
                await asyncio.sleep(0.05)
        task.cancel()
        assert len(await fetch("SELECT id FROM traces")) == 1

    with_stream(test)


def test_one_bad_trace_does_not_block_the_others(own_database):
    async def test(connection, add):
        good = trace_data()
        await add("not json")
        await add(trace_data(question="zero \0 byte"))
        await add(good)
        assert await worker.move_batch(connection) == 3
        assert await connection.xlen(settings.trace_stream) == 0
        assert [r["id"] for r in await fetch("SELECT id FROM traces")] == [good["id"]]

    with_stream(test)


def test_dropped_traces_are_counted_once(own_database):
    async def test(connection, add):
        note = {"id": "d1", "created_at": trace_data()["created_at"], "count": 4}
        await add(note, "dropped")
        await add(note, "dropped")
        await worker.move_batch(connection)
        assert [r["count"] for r in await fetch("SELECT count FROM dropped_traces")] == [4]

    with_stream(test)


def test_the_worker_checks_every_fifteen_seconds():
    assert type(settings).model_fields["worker_seconds"].default == 15
