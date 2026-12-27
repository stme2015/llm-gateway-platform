import asyncio
import logging
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import redis.asyncio as redis
from redis.exceptions import RedisError

from gateway.errors import GatewayError
from gateway.prices import cost
from gateway.usage import Usage, tokens_in, guess_output

log = logging.getLogger("gateway")

INDIA = timezone(timedelta(hours=5, minutes=30))
HOLD_MS = 10 * 60 * 1000  # frees money that a crashed gateway set aside
KEEP_MONTH_SECONDS = 70 * 24 * 3600

# Redis runs a script without interruption, so no other request can act between
# the checks and the writes. Nothing is written for a rejected request.
RESERVE = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local id, rpm = ARGV[1], tonumber(ARGV[2])
local budgets = {tonumber(ARGV[3]), tonumber(ARGV[4])}
local guesses = {tonumber(ARGV[5]), tonumber(ARGV[6])}

redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - 60000)
local count = redis.call('ZCARD', KEYS[1])
if count >= rpm then
    local blocking = redis.call('ZRANGE', KEYS[1], count - rpm, count - rpm, 'WITHSCORES')
    return {'rate', blocking[2] + 60000 - now}
end

local running, held = 0, {0, 0}
local all = redis.call('HGETALL', KEYS[3])
for i = 1, #all, 2 do
    local expires, tokens, money = string.match(all[i + 1], '(%d+) (%d+) (%d+)')
    if tonumber(expires) < now then
        redis.call('HDEL', KEYS[3], all[i])
    else
        running = running + 1
        held = {held[1] + tokens, held[2] + money}
    end
end

local used = redis.call('HMGET', KEYS[2], 'tokens', 'money')
for i, name in ipairs({'tokens', 'money'}) do
    local spent = tonumber(used[i] or 0)
    -- A budget below 0 means no limit.
    if budgets[i] >= 0 then
        local too_much = spent + held[i] + guesses[i] > budgets[i]
        -- With nothing running, one request may start even if its guess is too big.
        if spent >= budgets[i] or (running > 0 and too_much) then
            return {name, 0}
        end
    end
end

redis.call('ZADD', KEYS[1], now, id)
redis.call('PEXPIRE', KEYS[1], 60000)
redis.call('HSET', KEYS[3], id, string.format('%d %d %d', now + ARGV[7], guesses[1], guesses[2]))
redis.call('PEXPIRE', KEYS[3], ARGV[7])
return {'ok', 0}
"""


@dataclass
class Part:
    """The guessed size of one AI call."""

    model: str
    input_tokens: int
    output_tokens: int


@dataclass
class Hold:
    """What was set aside for one request."""

    id: str
    team_id: int
    month_key: str


def this_month() -> str:
    return datetime.now(INDIA).strftime("%Y-%m")


def month_key(team_id: int) -> str:
    return f"used:{team_id}:{this_month()}"


def held_key(team_id: int) -> str:
    return f"held:{team_id}"


class Limits:
    def __init__(self, connection: redis.Redis):
        self.redis = connection
        self.script = connection.register_script(RESERVE)

    async def reserve(
        self, team, request: dict, body_bytes: int, model: str, check: Part | None = None
    ) -> Hold:
        """"check" is a second AI call that this request needs, if any."""
        parts = [Part(model, tokens_in(body_bytes), guess_output(request))]
        if check:
            parts.append(check)
        hold = Hold(uuid.uuid4().hex, team["id"], month_key(team["id"]))
        no_limit = -1
        tokens, money = team["token_budget"], team["budget_inr"]
        try:
            result, wait_ms = await self.script(
                keys=[f"rate:{team['key_id']}", hold.month_key, held_key(team["id"])],
                args=[
                    hold.id,
                    team["rpm"],
                    no_limit if tokens is None else tokens,
                    no_limit if money is None else int(money * 1_000_000),
                    sum(p.input_tokens + p.output_tokens for p in parts),
                    sum(cost(p.model, p.input_tokens, p.output_tokens) for p in parts),
                    HOLD_MS,
                ],
            )
        except RedisError as e:
            log.error("Redis failed while checking limits: %s", type(e).__name__)
            raise GatewayError(
                503, "Limits cannot be checked right now. Try again soon.", "limits_unavailable"
            ) from None

        result = result.decode()
        if result == "rate":
            seconds = max(1, math.ceil(wait_ms / 1000))
            raise GatewayError(
                429,
                f"Rate limit reached: {team['rpm']} requests per minute for this key."
                f" Try again in {seconds} s.",
                "rate_limit_exceeded",
                {"Retry-After": str(seconds)},
            )
        if result != "ok":
            name = "token" if result == "tokens" else "rupee"
            raise GatewayError(
                429,
                f"This request does not fit in the team's monthly {name} budget.",
                "budget_exceeded",
            )
        return hold

    async def settle(self, hold: Hold, usages: list[Usage]) -> None:
        """Replaces the guess with what was really used. No usage gives everything back."""
        tokens = sum(sum(u.tokens) for u in usages)
        money = sum(cost(u.model, *u.tokens) for u in usages)
        try:
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.hdel(held_key(hold.team_id), hold.id)
                if tokens:
                    pipe.hincrby(hold.month_key, "tokens", tokens)
                    pipe.hincrby(hold.month_key, "money", money)
                    pipe.expire(hold.month_key, KEEP_MONTH_SECONDS)
                await pipe.execute()
        except RedisError as e:
            log.error(
                "Not counted: team=%s tokens=%s money=%s, %s",
                hold.team_id,
                tokens,
                money,
                type(e).__name__,
            )


_running = set()


async def finish_even_if_cancelled(work) -> None:
    """A customer who leaves cancels the request, but its budget must still be corrected."""
    task = asyncio.ensure_future(work)
    # asyncio keeps only a weak link to a task, so it could vanish before it ends.
    _running.add(task)
    task.add_done_callback(_running.discard)
    await asyncio.shield(task)
