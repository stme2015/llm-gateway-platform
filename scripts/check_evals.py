"""Runs an eval with only 2 cases: 8 real AI calls. Needs the gateway and the worker."""

import asyncio
import time

import asyncpg
import httpx

from control_plane.evals import start_run
from scripts.check_gateway import URL, show
from shared.db import database_url
from shared.redis_client import connect_redis
from shared.settings import settings

CASES = [1, 11]
CALLS = 8
MAX_SECONDS = 240


async def begin() -> int:
    connection = connect_redis()
    try:
        async with asyncpg.create_pool(database_url(), min_size=1, max_size=2) as db:
            return await start_run(db, connection, case_ids=CASES)
    finally:
        await connection.aclose()


def run_checks(client: httpx.Client) -> bool:
    path = f"/api/evals/runs/{asyncio.run(begin())}"
    end = time.monotonic() + MAX_SECONDS
    run = client.get(path).json()
    while run["status"] != "done" and time.monotonic() < end:
        time.sleep(3)
        run = client.get(path).json()
    for r in run["results"]:
        print(
            f"         case {r['case_id']}, v{r['version']}, {r['model']}: {r['decision']}"
            f" (correct: {r['expected']}), {r['ms']:.0f} ms, Rs {r['cost_inr']:.6f}"
            f"{', error ' + r['error'] if r['error'] else ''}"
        )
    for p in run["pairs"]:
        print(
            f"         v{p['version']} on {p['model']}: {p['correct']} correct, {p['wrong']} wrong,"
            f" {p['errors']} errors, p50 {p['p50_ms']} ms, Rs {p['cost_inr']:.6f}"
        )
    results = [
        show("run is done", run["status"] == "done", f"{run['calls_done']} of {CALLS} calls"),
        show("no errors", not any(p["errors"] for p in run["pairs"]), "answers may still be wrong"),
    ]
    traces, end = [], time.monotonic() + settings.worker_seconds + 10
    while len(traces) < CALLS and time.monotonic() < end:
        time.sleep(3)
        traces = client.get(f"/api/traces?session=eval-{run['id']}").json()["traces"]
    right = {t["id"]: (t["model"], t["prompt_version"]) for t in traces}
    ok = right == {r["trace_id"]: (r["model"], r["version"]) for r in run["results"]}
    results.append(show("a trace for each call", ok, f"{len(traces)} traces, same model and version"))
    print(f"{sum(results)} of {len(results)} checks passed")
    return all(results)


if __name__ == "__main__":
    with httpx.Client(base_url=URL, timeout=60) as http:
        raise SystemExit(0 if run_checks(http) else 1)
