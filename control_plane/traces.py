"""Read-only paths for the dashboard and the traces screen. They need no key."""

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request

from gateway.errors import error
from gateway.providers import ready_providers

router = APIRouter(prefix="/api")

Hours = Annotated[int, Query(ge=1, le=24 * 90)]

IS_ERROR = "(status >= 500 OR error IS NOT DISTINCT FROM 'stream_broken')"
IS_REFUSED = "(status BETWEEN 400 AND 499)"
IS_OK = f"NOT {IS_ERROR} AND NOT {IS_REFUSED}"
# A customer who left early did not wait for the full answer.
IS_COMPLETE = "(status = 200 AND error IS NULL)"
IN_PERIOD = "created_at > now() - make_interval(hours => $1)"

SUMMARY = f"""
SELECT count(*) AS requests,
    count(*) FILTER (WHERE {IS_ERROR}) AS errors,
    count(*) FILTER (WHERE {IS_REFUSED}) AS refused,
    count(*) FILTER (WHERE fallback) AS fallbacks,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms) FILTER (WHERE {IS_COMPLETE}) AS p50_ms,
    percentile_cont(0.95) WITHIN GROUP (ORDER BY total_ms) FILTER (WHERE {IS_COMPLETE}) AS p95_ms,
    percentile_cont(0.95) WITHIN GROUP (ORDER BY overhead_ms)
        FILTER (WHERE {IS_COMPLETE}) AS overhead_p95_ms,
    avg(cache_hit::int)::float AS cache_hit_rate
FROM traces WHERE {IN_PERIOD}
"""
BY_TEAM = f"""
SELECT team, count(*) AS requests, sum(input_tokens + output_tokens)::bigint AS tokens,
    sum(cost_micro_inr)::bigint AS money
FROM traces WHERE {IN_PERIOD} GROUP BY team_id, team ORDER BY money DESC, team
"""
# A skipped AI was never asked, and a refused request says nothing about the AI's health.
BY_MODEL = f"""
SELECT t->>'model' AS model, count(*) AS tries,
    count(*) FILTER (WHERE t->>'error' IS NOT NULL) AS failures,
    avg((t->>'ms')::float) FILTER (WHERE t->>'error' IS NULL) AS average_ms
FROM traces, jsonb_array_elements(tries) t
WHERE {IN_PERIOD} AND NOT coalesce((t->>'ignore')::boolean, false)
GROUP BY 1
"""
LIST_COLUMNS = (
    "number, id, created_at, team, policy, provider, model, input_tokens, output_tokens,"
    " cost_micro_inr, total_ms, overhead_ms, cache_hit, fallback, stream, status, error, hidden,"
    " session, question, prompt, prompt_version"
)


def rounded(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits)


def rupees(micro: int) -> float:
    return micro / 1_000_000


def as_json(row) -> dict:
    data = dict(row)
    data["cost_inr"] = rupees(data.pop("cost_micro_inr"))
    data["created_at"] = data["created_at"].isoformat()
    return data


def ai_health(breakers, rows) -> list[dict]:
    seen = {row["model"]: row for row in rows}
    result = []
    for provider in ready_providers():
        breaker = breakers[provider.model]
        row = seen.get(provider.model)
        rest = breaker.rest_until - breaker.clock() if breaker.is_open else 0
        result.append(
            {
                "provider": provider.name,
                "model": provider.model,
                "state": "resting" if breaker.is_open else "ready",
                "rest_seconds": max(0, round(rest)),
                "tries": row["tries"] if row else 0,
                "failures": row["failures"] if row else 0,
                "average_ms": rounded(row["average_ms"]) if row else None,
            }
        )
    return result


@router.get("/summary")
async def summary(request: Request, hours: Hours = 24):
    state = request.app.state
    async with state.db.acquire() as db:
        totals = await db.fetchrow(SUMMARY, hours)
        teams = await db.fetch(BY_TEAM, hours)
        models = await db.fetch(BY_MODEL, hours)
        dropped = await db.fetchval(
            f"SELECT coalesce(sum(count), 0)::bigint FROM dropped_traces WHERE {IN_PERIOD}", hours
        )
    count = totals["requests"]
    return {
        "hours": hours,
        "requests": count,
        "errors": totals["errors"],
        "error_rate": rounded(totals["errors"] / count, 4) if count else None,
        "refused": totals["refused"],
        "fallbacks": totals["fallbacks"],
        "p50_ms": rounded(totals["p50_ms"]),
        "p95_ms": rounded(totals["p95_ms"]),
        "overhead_p95_ms": rounded(totals["overhead_p95_ms"]),
        "cache_hit_rate": rounded(totals["cache_hit_rate"], 4),
        "dropped_traces": dropped,
        "spend_by_team": [
            {
                "team": t["team"],
                "requests": t["requests"],
                "tokens": t["tokens"],
                "spend_inr": rupees(t["money"]),
            }
            for t in teams
        ],
        "ai_health": ai_health(state.breakers, models),
    }


@router.get("/traces")
async def list_traces(
    request: Request,
    hours: Hours = 24,
    team: str | None = None,
    provider: str | None = None,
    status: Literal["ok", "refused", "error"] | None = None,
    fallback: bool | None = None,
    session: str | None = None,
    before: int | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
):
    """Newest first. "before" is the "next" value of the page before."""
    where, values = [IN_PERIOD], [hours]
    for column, value in (
        ("team =", team),
        ("provider =", provider),
        ("fallback =", fallback),
        ("session =", session),
        ("number <", before),
    ):
        if value is not None:
            values.append(value)
            where.append(f"{column} ${len(values)}")
    if status:
        where.append({"ok": IS_OK, "refused": IS_REFUSED, "error": IS_ERROR}[status])
    rows = await request.app.state.db.fetch(
        f"SELECT {LIST_COLUMNS} FROM traces WHERE {' AND '.join(where)}"
        f" ORDER BY number DESC LIMIT {limit + 1}",
        *values,
    )
    page = [as_json(row) for row in rows[:limit]]
    following = page[-1]["number"] if len(rows) > limit else None
    return {"traces": page, "next": following}


@router.get("/traces/{trace_id}")
async def one_trace(request: Request, trace_id: str):
    row = await request.app.state.db.fetchrow(
        f"SELECT {LIST_COLUMNS}, tries, overhead_parts, answer FROM traces WHERE id = $1", trace_id
    )
    if row is None:
        return error(404, "No trace with this ID. A new trace needs a few seconds.", "not_found")
    data = as_json(row)
    for name in ("tries", "overhead_parts"):
        data[name] = json.loads(data[name])
    return data
