from typing import Annotated

import asyncpg
from fastapi import APIRouter, Depends, Path, Request
from redis.exceptions import RedisError

from control_plane.admin import need_password, read_body
from gateway.errors import GatewayError
from refund_agent.orders import today
from shared.settings import settings
from worker.cases import BY_ID, CASES, facts

router = APIRouter(prefix="/api/evals/runs")

PROMPT = "refund-check"
MAX_RUNS_A_DAY = 2

PAIRS = """
SELECT run_id, version, model,
    count(*) FILTER (WHERE outcome = 'correct') AS correct,
    count(*) FILTER (WHERE outcome = 'wrong') AS wrong,
    count(*) FILTER (WHERE outcome = 'error') AS errors,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY ms) FILTER (WHERE outcome <> 'error') AS p50_ms,
    sum(cost_micro_inr)::bigint AS money
FROM eval_results WHERE run_id = ANY($1::bigint[])
GROUP BY run_id, version, model ORDER BY model, version
"""


async def start_run(db: asyncpg.Pool, redis, versions=None, case_ids=None) -> int:
    """Saves a run and tells the worker about it. Returns its ID."""
    day = today()
    async with db.acquire() as connection, connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock(hashtext('eval runs'))")
        known = [
            row["version"]
            for row in await connection.fetch(
                "SELECT version FROM prompts WHERE name = $1 ORDER BY version", PROMPT
            )
        ]
        versions = versions or known[-2:]
        if len(set(versions)) != 2 or not set(versions) <= set(known):
            raise GatewayError(400, "'versions' must be two saved versions.", "invalid_versions")
        count = await connection.fetchval(
            "SELECT count(*) FROM eval_runs WHERE day = $1 AND status <> 'not_started'", day
        )
        if count >= MAX_RUNS_A_DAY:
            raise GatewayError(
                429, f"Only {MAX_RUNS_A_DAY} eval runs a day are allowed.", "too_many_runs"
            )
        if await connection.fetchval(
            "SELECT count(*) FROM eval_runs WHERE status IN ('waiting', 'running')"
        ):
            raise GatewayError(409, "Another eval run is not finished yet.", "run_in_progress")
        run_id = await connection.fetchval(
            "INSERT INTO eval_runs (day, status, prompt, versions, models, case_ids)"
            " VALUES ($1, 'waiting', $2, $3, $4, $5) RETURNING id",
            day, PROMPT, sorted(versions), [settings.groq_small_model, settings.gemini_model],
            case_ids or [case["id"] for case in CASES],
        )
    try:
        # The worker already reads this stream, so a run needs no extra polling.
        await redis.xadd(settings.trace_stream, {"eval": run_id})
    except RedisError:
        await db.execute("UPDATE eval_runs SET status = 'not_started' WHERE id = $1", run_id)
        raise GatewayError(503, "The worker cannot be reached.", "worker_unreachable") from None
    return run_id


def pair_json(row) -> dict:
    judged = row["correct"] + row["wrong"]
    return {
        "version": row["version"],
        "model": row["model"],
        "correct": row["correct"],
        "wrong": row["wrong"],
        "errors": row["errors"],
        "accuracy": round(row["correct"] / judged, 4) if judged else None,
        "p50_ms": None if row["p50_ms"] is None else round(row["p50_ms"], 1),
        "cost_inr": row["money"] / 1_000_000,
    }


def run_json(run, pairs) -> dict:
    mine = [p for p in pairs if p["run_id"] == run["id"]]
    return {
        "id": run["id"],
        "status": run["status"],
        "created_at": run["created_at"].isoformat(),
        "finished_at": run["finished_at"] and run["finished_at"].isoformat(),
        "prompt": run["prompt"],
        "versions": run["versions"],
        "models": run["models"],
        "calls_done": sum(p["correct"] + p["wrong"] + p["errors"] for p in mine),
        "calls_total": len(run["case_ids"]) * len(run["versions"]) * len(run["models"]),
        "pairs": [pair_json(p) for p in mine],
    }


@router.get("")
async def list_runs(request: Request):
    db = request.app.state.db
    runs = await db.fetch("SELECT * FROM eval_runs ORDER BY id DESC LIMIT 20")
    pairs = await db.fetch(PAIRS, [run["id"] for run in runs])
    return {"runs": [run_json(run, pairs) for run in runs]}


@router.get("/{run_id}")
async def one_run(request: Request, run_id: Annotated[int, Path(ge=1, le=2**62)]):
    db = request.app.state.db
    run = await db.fetchrow("SELECT * FROM eval_runs WHERE id = $1", run_id)
    if run is None:
        raise GatewayError(404, "There is no run with this ID.", "not_found")
    results = await db.fetch(
        "SELECT case_id, version, model, outcome, expected, decision, reason, error, ms,"
        " cost_micro_inr, trace_id FROM eval_results WHERE run_id = $1"
        " ORDER BY case_id, model, version",
        run_id,
    )
    cases = [
        {
            "id": number,
            "message": BY_ID[number]["message"],
            "facts": facts(BY_ID[number]["order"]),
            "expected": BY_ID[number]["expected"],
        }
        for number in run["case_ids"]
        if number in BY_ID
    ]
    shown = []
    for row in results:
        data = dict(row)
        data["cost_inr"] = data.pop("cost_micro_inr") / 1_000_000
        shown.append(data)
    pairs = await db.fetch(PAIRS, [run_id])
    return {**run_json(run, pairs), "cases": cases, "results": shown}


@router.post("", dependencies=[Depends(need_password)])
async def start(request: Request):
    versions = (await read_body(request)).get("versions")
    if versions is not None and (
        not isinstance(versions, list) or not all(type(v) is int for v in versions)
    ):
        raise GatewayError(400, "'versions' must be two saved versions.", "invalid_versions")
    state = request.app.state
    return {"id": await start_run(state.db, state.redis, versions)}
