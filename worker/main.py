"""Moves traces from the Redis stream to Postgres."""

import asyncio
import json
import logging
from datetime import datetime

import asyncpg
from redis.exceptions import RedisError

from shared.db import database_url
from shared.redis_client import connect_redis
from shared.settings import settings
from worker.evals import run_eval, unfinished_runs

log = logging.getLogger("worker")

BATCH = 200
CONNECT_SECONDS = 10
COLUMNS = (
    "id", "created_at", "team_id", "team", "policy", "provider", "model", "tries",
    "input_tokens", "output_tokens", "cost_micro_inr", "total_ms", "overhead_ms",
    "overhead_parts", "cache_hit", "fallback", "stream", "status", "error", "hidden",
    "session", "question", "answer", "prompt", "prompt_version",
)
# The same trace may arrive twice, for example if the worker stops before it removes it.
SAVE_TRACE = (
    f"INSERT INTO traces ({', '.join(COLUMNS)})"
    f" VALUES ({', '.join(f'${i + 1}' for i in range(len(COLUMNS)))})"
    " ON CONFLICT (id) DO NOTHING"
)
SAVE_DROPPED = (
    "INSERT INTO dropped_traces (id, created_at, count) VALUES ($1, $2, $3)"
    " ON CONFLICT (id) DO NOTHING"
)


def read_entry(fields: dict) -> tuple[str, tuple]:
    """Returns the SQL and its values."""
    if b"dropped" in fields:
        note = json.loads(fields[b"dropped"])
        return SAVE_DROPPED, (
            note["id"], datetime.fromisoformat(note["created_at"]), note["count"]
        )
    data = json.loads(fields[b"trace"])
    data["created_at"] = datetime.fromisoformat(data["created_at"])
    for name in ("tries", "overhead_parts"):
        data[name] = json.dumps(data[name])
    return SAVE_TRACE, tuple(data.get(name) for name in COLUMNS)


async def save(rows: list[tuple[str, tuple]]) -> None:
    # Opened for each batch, so that Neon can sleep when there is nothing to save.
    db = await asyncpg.connect(database_url(), timeout=CONNECT_SECONDS)
    try:
        try:
            async with db.transaction():
                for sql in (SAVE_TRACE, SAVE_DROPPED):
                    values = [v for s, v in rows if s == sql]
                    if values:
                        await db.executemany(sql, values)
        except (asyncpg.DataError, asyncpg.IntegrityConstraintViolationError):
            # One bad trace must not block the others for ever.
            for sql, values in rows:
                try:
                    await db.execute(sql, *values)
                except (asyncpg.DataError, asyncpg.IntegrityConstraintViolationError) as e:
                    log.error("trace=%s cannot be saved: %s", values[0], type(e).__name__)
    finally:
        await db.close()


async def move_batch(connection, eval_runs: set[int] | None = None) -> int:
    """Saves one batch and returns its size. Entries are removed only after they are saved.

    The numbers of new eval runs are added to eval_runs.
    """
    entries = await connection.xrange(settings.trace_stream, count=BATCH)
    if not entries:
        return 0
    rows = []
    for number, fields in entries:
        try:
            if b"eval" in fields:
                if eval_runs is not None:
                    eval_runs.add(int(fields[b"eval"]))
                continue
            rows.append(read_entry(fields))
        except (ValueError, KeyError, TypeError) as e:
            log.error("entry=%s is broken: %s", number, type(e).__name__)
    if rows:
        await save(rows)
    await connection.xdel(settings.trace_stream, *(number for number, _ in entries))
    return len(entries)


def look_after_evals(waiting: set[int], jobs: dict[int, asyncio.Task]) -> None:
    """Starts new eval runs in the background, so that traces are still saved."""
    for run_id, job in list(jobs.items()):
        if not job.done():
            continue
        del jobs[run_id]
        if job.exception():
            # The run stays in the list, so it starts again and skips what is done.
            log.error("eval run %s stopped: %s", run_id, type(job.exception()).__name__)
        elif job.result():
            waiting.discard(run_id)
    for run_id in waiting - jobs.keys():
        jobs[run_id] = asyncio.create_task(run_eval(run_id))


async def run() -> None:
    connection = connect_redis()
    waiting: set[int] = set()
    jobs: dict[int, asyncio.Task] = {}
    looked_for_old_runs = False
    while True:
        try:
            if not looked_for_old_runs:
                waiting.update(await unfinished_runs())
                looked_for_old_runs = True
            while await move_batch(connection, waiting) == BATCH:
                pass
        except (
            RedisError, OSError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError
        ) as e:
            # The traces are still in the stream, so the next round tries again.
            log.error("Traces were not saved: %s", type(e).__name__)
        look_after_evals(waiting, jobs)
        await asyncio.sleep(settings.worker_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
