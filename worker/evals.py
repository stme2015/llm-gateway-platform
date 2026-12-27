"""Runs an eval: every case with two prompt versions on two models, through the gateway."""

import asyncio
import json
import logging
import time

import asyncpg
import httpx

from gateway.demo import new_team_key
from shared.db import database_url
from shared.settings import settings
from worker.cases import BY_ID, facts

log = logging.getLogger("worker")

GATEWAY_SECONDS = 100
START_TRIES = 30
DECISIONS = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["approve", "refuse", "human"]},
        "reason": {"type": "string"},
    },
    "required": ["decision", "reason"],
}


def new_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=settings.gateway_url, timeout=GATEWAY_SECONDS)


async def unfinished_runs() -> list[int]:
    db = await asyncpg.connect(database_url(), timeout=10)
    try:
        rows = await db.fetch("SELECT id FROM eval_runs WHERE status IN ('waiting', 'running')")
        return [row["id"] for row in rows]
    finally:
        await db.close()


async def post(http: httpx.AsyncClient, headers: dict, body: dict) -> httpx.Response:
    """Waits for a gateway that is still starting. That is not a mistake of the AI."""
    for _ in range(START_TRIES):
        try:
            return await http.post("/v1/chat/completions", headers=headers, json=body)
        except httpx.ConnectError:
            await asyncio.sleep(2)
    raise ConnectionError("the gateway does not answer")


async def ask(http, key: str, run, case: dict, version: int, model: str) -> dict:
    """Asks one question and judges the answer."""
    body = {
        "model": model,
        "fallback": False,
        "temperature": 0,
        "prompt": {
            "name": run["prompt"], "version": version, "variables": {"order": facts(case["order"])}
        },
        "messages": [{"role": "user", "content": case["message"]}],
        "response_format": {
            "type": "json_schema", "json_schema": {"name": "decision", "schema": DECISIONS}
        },
    }
    headers = {"Authorization": f"Bearer {key}", "X-Tomato-Session": f"eval-{run['id']}"}
    result = {"outcome": "error", "decision": None, "reason": None, "error": None}
    start = time.perf_counter()
    cost, trace_id = 0.0, None
    try:
        r = await post(http, headers, body)
        cost = float(r.headers.get("x-tomato-cost-inr", 0))
        trace_id = r.headers.get("x-tomato-trace-id")
        if r.status_code == 200:
            data = json.loads(r.json()["choices"][0]["message"]["content"])
            result["decision"], result["reason"] = data["decision"], data["reason"][:300]
            good = data["decision"] == case["expected"]
            result["outcome"] = "correct" if good else "wrong"
        else:
            result["error"] = r.json()["error"]["code"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        result["error"] = type(e).__name__
    ms = (time.perf_counter() - start) * 1000
    return {**result, "ms": ms, "cost": round(cost * 1_000_000), "trace_id": trace_id}


async def run_model(db: asyncpg.Pool, http, key: str, run, model: str) -> None:
    """Asks one model all questions that have no result yet, one after another."""
    done = {
        (row["case_id"], row["version"])
        for row in await db.fetch(
            "SELECT case_id, version FROM eval_results WHERE run_id = $1 AND model = $2",
            run["id"], model,
        )
    }
    gap = 60 / settings.eval_calls_a_minute
    for case_id in run["case_ids"]:
        for version in run["versions"]:
            if (case_id, version) in done:
                continue
            case = BY_ID[case_id]
            start = time.monotonic()
            r = await ask(http, key, run, case, version, model)
            await db.execute(
                "INSERT INTO eval_results (run_id, case_id, version, model, outcome, expected,"
                " decision, reason, error, ms, cost_micro_inr, trace_id)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)"
                " ON CONFLICT DO NOTHING",
                run["id"], case_id, version, model, r["outcome"], case["expected"],
                r["decision"], r["reason"], r["error"], r["ms"], r["cost"], r["trace_id"],
            )
            await asyncio.sleep(max(0, start + gap - time.monotonic()))


async def run_eval(run_id: int) -> bool:
    """Returns False if another worker is busy with this run."""
    async with asyncpg.create_pool(database_url(), min_size=1, max_size=4) as db:
        # The lock ends when this connection closes, so a crashed worker cannot keep it.
        async with db.acquire() as keeper:
            if not await keeper.fetchval("SELECT pg_try_advisory_lock(7, $1::int)", run_id):
                return False
            run = await keeper.fetchrow(
                "UPDATE eval_runs SET status = 'running'"
                " WHERE id = $1 AND status IN ('waiting', 'running') RETURNING *",
                run_id,
            )
            if run is None:
                return True
            log.info("eval run %s starts", run_id)
            key = await new_team_key(
                db, settings.evals_team, settings.evals_rpm, settings.evals_budget_inr
            )
            async with new_http() as http:
                await asyncio.gather(*(run_model(db, http, key, run, m) for m in run["models"]))
            await keeper.execute(
                "UPDATE eval_runs SET status = 'done', finished_at = now() WHERE id = $1", run_id
            )
            log.info("eval run %s is done", run_id)
            return True
