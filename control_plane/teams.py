import math
from decimal import Decimal
from typing import Annotated

import asyncpg
from fastapi import APIRouter, Depends, Path, Query, Request

from control_plane.admin import need_password, read_body
from gateway.errors import GatewayError
from gateway.routing import POLICIES
from gateway.traces import clean
from shared.teams import CACHE_FIELDS, add_team

router = APIRouter(prefix="/api/teams")

MAX_NAME = 60
MAX_TOPICS, MAX_TOPIC_LETTERS = 50, 100
MAX_TOKENS = 10**12
MAX_HOURS = 720
TEAM_FIELDS = ("policy", "token_budget", "budget_inr", "blocked_topics", *CACHE_FIELDS)

LIST = """
SELECT t.id, t.name, t.policy, t.token_budget, t.budget_inr, t.blocked_topics, t.created_at,
    t.cache_on, t.cache_cutoff, t.cache_ttl_hours,
    (SELECT max(rpm) FROM api_keys WHERE team_id = t.id) AS rpm,
    u.requests, u.tokens, u.money
FROM teams t LEFT JOIN LATERAL (
    SELECT count(*) AS requests, coalesce(sum(input_tokens + output_tokens), 0)::bigint AS tokens,
        coalesce(sum(cost_micro_inr), 0)::bigint AS money
    FROM traces WHERE team_id = t.id
        AND created_at >= date_trunc('month', now(), 'Asia/Kolkata')
) u ON true
"""


def _is_number(value, low, high) -> bool:
    # type() is used because isinstance(True, int) is True in Python.
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


def read_fields(body: dict) -> dict:
    """Returns only the fields that were sent. A budget of null means no limit."""
    fields = {k: body[k] for k in (*TEAM_FIELDS, "rpm") if k in body}

    def refuse(name, rule):
        raise GatewayError(400, f"'{name}' must be {rule}.", f"invalid_{name}")

    if fields.get("policy", POLICIES[0]) not in POLICIES:
        refuse("policy", f"one of {', '.join(POLICIES)}")
    rpm = fields.get("rpm", 1)
    if type(rpm) is not int or not 1 <= rpm <= 1_000_000:
        refuse("rpm", "a whole number of at least 1")
    tokens = fields.get("token_budget")
    if tokens is not None and (type(tokens) is not int or not 0 <= tokens <= MAX_TOKENS):
        refuse("token_budget", "a whole number, 0 or more, or null")
    money = fields.get("budget_inr")
    if money is not None:
        if not _is_number(money, 0, 10_000_000):
            refuse("budget_inr", "a number, 0 or more, or null")
        fields["budget_inr"] = Decimal(str(money))
    topics = fields.get("blocked_topics", [])
    if (
        not isinstance(topics, list)
        or len(topics) > MAX_TOPICS
        or not all(isinstance(t, str) and 0 < len(t.strip()) <= MAX_TOPIC_LETTERS for t in topics)
    ):
        refuse("blocked_topics", f"a list of up to {MAX_TOPICS} short texts")
    if type(fields.get("cache_on", True)) is not bool:
        refuse("cache_on", "true or false")
    if not _is_number(fields.get("cache_cutoff", 1), 0, 1):
        refuse("cache_cutoff", "a number from 0 to 1")
    hours = fields.get("cache_ttl_hours", 1)
    if type(hours) is not int or not 1 <= hours <= MAX_HOURS:
        refuse("cache_ttl_hours", f"a whole number from 1 to {MAX_HOURS}")
    if topics:
        fields["blocked_topics"] = [clean(t).strip() for t in topics]
    return fields


def as_json(row) -> dict:
    data = dict(row)
    money = data.pop("money")
    data["budget_inr"] = None if data["budget_inr"] is None else float(data["budget_inr"])
    data["created_at"] = data["created_at"].isoformat()
    data["this_month"] = {
        "requests": data.pop("requests"), "tokens": data.pop("tokens"),
        "spend_inr": money / 1_000_000,
    }
    return data


@router.get("")
async def list_teams(
    request: Request,
    before: Annotated[int | None, Query(ge=1, le=2**62)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
):
    """Newest first. "before" is the "next" value of the page before."""
    rows = await request.app.state.db.fetch(
        f"{LIST} WHERE t.id < $1 ORDER BY t.id DESC LIMIT $2", before or 2**62, limit + 1
    )
    page = [as_json(row) for row in rows[:limit]]
    return {"teams": page, "next": page[-1]["id"] if len(rows) > limit else None}


@router.post("", dependencies=[Depends(need_password)])
async def create_team(request: Request):
    """The answer is the only place where the key is ever shown."""
    body = await read_body(request)
    name = body.get("name")
    if not isinstance(name, str) or not 0 < len(clean(name).strip()) <= MAX_NAME:
        raise GatewayError(400, f"'name' must have 1 to {MAX_NAME} letters.", "invalid_name")
    name = clean(name).strip()
    fields = read_fields(body)
    async with request.app.state.db.acquire() as db:
        try:
            key = await add_team(db, name, **fields)
        except asyncpg.UniqueViolationError:
            raise GatewayError(409, "A team with this name exists.", "name_taken") from None
        team_id = await db.fetchval("SELECT id FROM teams WHERE name = $1", name)
    return {"id": team_id, "name": name, "api_key": key}


@router.patch("/{team_id}", dependencies=[Depends(need_password)])
async def change_team(request: Request, team_id: Annotated[int, Path(ge=1, le=2**62)]):
    fields = read_fields(await read_body(request))
    if not fields:
        raise GatewayError(400, "Nothing to change was sent.", "invalid_body")
    async with request.app.state.db.acquire() as db, db.transaction():
        if not await db.fetchval("SELECT id FROM teams WHERE id = $1 FOR UPDATE", team_id):
            raise GatewayError(404, "There is no team with this ID.", "not_found")
        for name in TEAM_FIELDS:
            if name in fields:
                # The column name comes from our own list, never from the request.
                await db.execute(
                    f"UPDATE teams SET {name} = $1 WHERE id = $2", fields[name], team_id
                )
        if "rpm" in fields:
            await db.execute(
                "UPDATE api_keys SET rpm = $1 WHERE team_id = $2", fields["rpm"], team_id
            )
        return as_json(await db.fetchrow(f"{LIST} WHERE t.id = $1", team_id))
