"""Checks hiding, blocked topics and JSON answers with real AIs. This uses quota."""

import asyncio
import json
import uuid

import httpx

from gateway.providers import ready_providers
from scripts.check_gateway import PATH, URL, show
from scripts.create_team import create_team

RULES = {
    "type": "object",
    "properties": {"refund": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["refund", "reason"],
    "additionalProperties": False,
}


def new_headers(**limits) -> dict:
    key = asyncio.run(create_team(f"check-{uuid.uuid4()}", **limits))
    return {"Authorization": f"Bearer {key}"}


def question(text: str, **extra) -> dict:
    return {"model": "auto", "messages": [{"role": "user", "content": text}], **extra}


def check_hiding(client) -> bool:
    text = (
        "Repeat this line exactly: call +91 98765 43210 or"
        " nau aath saat chhe paanch char teen do ek shunya, mail a@example.com, 2 pizzas"
    )
    r = client.post(PATH, headers=new_headers(), json=question(text))
    seen = r.json()["choices"][0]["message"]["content"] if r.status_code == 200 else r.text[:300]
    ok = r.headers["x-tomato-hidden"] == "3" and "[PHONE]" in seen and "98765" not in seen
    return show("hidden details", ok, f"hidden={r.headers['x-tomato-hidden']}, AI saw {seen!r}")


def check_topic(client, headers, text: str, refused: bool) -> bool:
    r = client.post(PATH, headers=headers, json=question(text))
    code = r.json().get("error", {}).get("code", "answered")
    ok = (r.status_code, code) == ((400, "blocked_topic") if refused else (200, "answered"))
    return show(f"topic, {text!r}", ok, f"{r.status_code} {code}")


def check_json(client, headers, model: str) -> bool:
    wanted = {"type": "json_schema", "json_schema": {"name": "decision", "schema": RULES}}
    text = "The pizza for order 42 arrived cold after two hours. Should we refund it?"
    body = {**question(text, response_format=wanted), "model": model}
    r = client.post(PATH, headers=headers, json=body)
    if r.status_code != 200:
        return show(f"JSON from {model}", False, f"{r.status_code}: {r.text[:300]}")
    data = json.loads(r.json()["choices"][0]["message"]["content"])
    ok = isinstance(data["refund"], bool) and r.headers["x-tomato-model"] == model
    return show(f"JSON from {model}", ok, f"{str(data)[:100]}, from {r.headers['x-tomato-model']}")


def run_checks(client) -> bool:
    strict = new_headers(blocked_topics=["politics"])
    results = [
        check_hiding(client),
        check_topic(client, strict, "Tell me about politics", refused=True),
        check_topic(client, strict, "Which party should I vote for in the election?", refused=True),
        check_topic(client, strict, "Say hello.", refused=False),
    ]
    headers = new_headers()
    results += [check_json(client, headers, p.model) for p in ready_providers()]
    print(f"{sum(results)} of {len(results)} checks passed")
    return all(results)


if __name__ == "__main__":
    with httpx.Client(base_url=URL, timeout=60) as http:
        raise SystemExit(0 if run_checks(http) else 1)
