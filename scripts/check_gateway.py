"""Sends real questions through a running gateway. This uses provider quota."""

import asyncio
import json
import time
import uuid

import httpx

from gateway.providers import ready_providers
from scripts.create_team import create_team

URL = "http://127.0.0.1:8000"
PATH = "/v1/chat/completions"
ORDER_QUESTION = {"role": "user", "content": "Where is order 42? Use the tool."}
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "find_order",
            "description": "Find an order by its number.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    }
]


def describe(r: httpx.Response) -> str:
    h = r.headers
    return (
        f"{h.get('x-tomato-model')}, fallback={h.get('x-tomato-fallback')},"
        f" overhead={h.get('x-tomato-overhead-ms')} ms, trace={h.get('x-tomato-trace-id')}"
    )


def show(name: str, ok: bool, detail: str) -> bool:
    print(f"{'OK    ' if ok else 'FAILED'} {name}: {detail}", flush=True)
    return ok


def ask(client, headers, body) -> tuple[httpx.Response, dict]:
    r = client.post(PATH, headers=headers, json=body)
    if r.status_code != 200:
        print(f"       {r.status_code}: {r.text[:300]}")
        return r, {}
    return r, r.json()["choices"][0]["message"]


def check_stream(client, headers) -> bool:
    body = {
        "model": "auto",
        "stream": True,
        "messages": [{"role": "user", "content": "Count from 1 to 20 in words."}],
    }
    start, first, pieces, last = time.perf_counter(), None, 0, ""
    with client.stream("POST", PATH, headers=headers, json=body) as r:
        for line in r.iter_lines():
            if line.startswith("data: "):
                first = first or time.perf_counter() - start
                pieces += 1
                last = line[6:]
    ok = r.status_code == 200 and pieces > 3 and last == "[DONE]"
    return show("stream", ok, f"{pieces} pieces, first after {first or 0:.2f} s, {describe(r)}")


def check_tool_call(client, headers, model) -> tuple[bool, dict]:
    # temperature is sent to learn whether every provider accepts it.
    body = {"model": model, "temperature": 0, "tools": TOOLS, "messages": [ORDER_QUESTION]}
    r, message = ask(client, headers, body)
    calls = message.get("tool_calls") or []
    # An answer from a backup model proves nothing about this model.
    ok = bool(calls) and r.headers.get("x-tomato-model") == model
    found = json.dumps(calls[0]["function"]) if calls else "no tool call"
    return show(f"tool call on {model}", ok, f"{found}, {describe(r)}"), message


def check_tool_result(client, headers, model, message, name) -> bool:
    result = {
        "role": "tool",
        "tool_call_id": message["tool_calls"][0]["id"],
        "content": '{"order_id": "42", "status": "out for delivery"}',
    }
    body = {"model": model, "tools": TOOLS, "messages": [ORDER_QUESTION, message, result]}
    r, reply = ask(client, headers, body)
    ok = bool(reply) and r.headers.get("x-tomato-model") == model
    return show(name, ok, f"{(reply.get('content') or '')[:80]!r}, {describe(r)}")


def check_chaos(client, headers) -> bool:
    body = {"model": "auto", "messages": [{"role": "user", "content": "Say hello."}]}
    r, reply = ask(client, {**headers, "X-Tomato-Chaos": "fail-provider=groq"}, body)
    ok = bool(reply) and r.headers.get("x-tomato-provider") != "groq"
    return show("chaos, groq off", ok, describe(r))


def run_checks(client, key: str) -> bool:
    headers = {"Authorization": f"Bearer {key}"}
    results = [check_stream(client, headers)]
    messages, gemini = {}, None
    for provider in ready_providers():
        ok, message = check_tool_call(client, headers, provider.model)
        results.append(ok)
        if ok:
            messages.setdefault(provider.name, message)
        if provider.name == "gemini":
            gemini = provider.model
    for name in ("groq", "gemini"):
        if gemini and name in messages:
            title = f"tool chat from {name}, continued on gemini"
            results.append(check_tool_result(client, headers, gemini, messages[name], title))
    results.append(check_chaos(client, headers))
    print(f"{sum(results)} of {len(results)} checks passed")
    return all(results)


if __name__ == "__main__":
    team_key = asyncio.run(create_team(f"check-{uuid.uuid4()}"))
    with httpx.Client(base_url=URL, timeout=60) as http:
        raise SystemExit(0 if run_checks(http, team_key) else 1)
