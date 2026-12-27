"""Checks token counts and limits with real AIs through a running gateway. This uses quota."""

import asyncio
import json
import uuid

import asyncpg
import httpx
import redis.asyncio as redis

from gateway.limits import month_key
from gateway.providers import ready_providers
from scripts.check_gateway import PATH, URL, show
from scripts.create_team import create_team
from shared.keys import hash_key
from shared.settings import settings


async def counted(key: str) -> tuple[int, float]:
    """Reads the tokens and rupees that the gateway counted for a team."""
    db = await asyncpg.connect(settings.database_url)
    connection = redis.from_url(settings.redis_url)
    try:
        team_id = await db.fetchval(
            "SELECT team_id FROM api_keys WHERE key_hash = $1", hash_key(key)
        )
        tokens, money = await connection.hmget(month_key(team_id), "tokens", "money")
        return int(tokens or 0), int(money or 0) / 1_000_000
    finally:
        await connection.aclose()
        await db.close()


def check_count(client, model: str) -> bool:
    key = asyncio.run(create_team(f"check-{uuid.uuid4()}"))
    body = {
        "model": model,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "Name three fruits."}],
    }
    usage, last = None, ""
    with client.stream("POST", PATH, headers={"Authorization": f"Bearer {key}"}, json=body) as r:
        r_model = r.headers.get("x-tomato-model")
        for line in r.iter_lines():
            if line.startswith("data: "):
                last = line[6:]
                if last != "[DONE]":
                    usage = json.loads(last).get("usage") or usage
            elif r.status_code != 200:
                print(f"       {r.status_code}: {line[:300]}")
    tokens, rupees = asyncio.run(counted(key))
    if usage is None:
        return show(f"token count, {model}", False, f"none sent, {tokens} tokens estimated")
    sent = max(usage["total_tokens"], usage["prompt_tokens"] + usage["completion_tokens"])
    ok = r_model == model and last == "[DONE]" and tokens == sent
    detail = f"provider sent {sent}, we counted {tokens}, cost Rs {rupees:.6f}, from {r_model}"
    return show(f"token count, {model}", ok, detail)


def check_rate_limit(client) -> bool:
    key = asyncio.run(create_team(f"check-{uuid.uuid4()}", "cheapest", rpm=2))
    body = {"model": "auto", "messages": [{"role": "user", "content": "Say hello."}]}
    replies = [
        client.post(PATH, headers={"Authorization": f"Bearer {key}"}, json=body) for _ in range(3)
    ]
    codes = [r.status_code for r in replies]
    message = replies[2].json().get("error", {}).get("message", "no error")
    return show("third question with rpm 2", codes == [200, 200, 429], f"{codes}, {message}")


def run_checks(client) -> bool:
    results = [check_count(client, p.model) for p in ready_providers()]
    results.append(check_rate_limit(client))
    print(f"{sum(results)} of {len(results)} checks passed")
    return all(results)


if __name__ == "__main__":
    with httpx.Client(base_url=URL, timeout=60) as http:
        raise SystemExit(0 if run_checks(http) else 1)
