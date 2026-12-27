"""Load test with a FAKE AI: 50 streams at once, 500 requests, 3 runs. No provider is called.

The gateway, the fake AI and the customers are three programs on this computer.
Needs Postgres and Redis.
"""

import asyncio
import json
import statistics
import subprocess
import sys
import time
import uuid
from collections import Counter

import httpx
import redis
import uvicorn
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from gateway import main
from gateway.providers import Provider
from scripts.create_team import create_team
from shared.settings import settings

GATEWAY_PORT, FAKE_PORT = 8011, 8012
FAKE_AI = Provider("fake", f"http://127.0.0.1:{FAKE_PORT}", "none", "fake-model")
STREAMS, REQUESTS, RUNS = 50, 500, 3
FIRST_SECONDS, PIECES, PIECE_SECONDS = 0.3, 20, 0.05
QUESTION = {
    "model": "auto", "stream": True, "messages": [{"role": "user", "content": "Tell me a story."}],
}


def run_fake_ai() -> None:
    app = FastAPI()

    def piece(text, finish=None) -> str:
        choice = {"index": 0, "delta": {"content": text}, "finish_reason": finish}
        return f"data: {json.dumps({'choices': [choice]})}\n\n"

    async def answer():
        start = time.perf_counter()
        await asyncio.sleep(FIRST_SECONDS)
        for _ in range(PIECES):
            yield piece("fake ")
            await asyncio.sleep(PIECE_SECONDS)
        # A sleep is never exact, so the fake AI says how long it really took.
        yield piece(f"took={(time.perf_counter() - start) * 1000:.1f}", "stop")
        yield "data: [DONE]\n\n"

    @app.post("/chat/completions")
    async def chat():
        return StreamingResponse(answer(), media_type="text/event-stream")

    uvicorn.run(app, host="127.0.0.1", port=FAKE_PORT, log_level="warning")


def run_gateway(name: str) -> None:
    # Fake answers must never reach the real traces.
    settings.trace_stream = name
    # A new demo key would break a gateway that runs on this computer.
    settings.demo_team = f"{name}-demo"
    settings.cache = False
    main.ready_providers = lambda: [FAKE_AI]
    uvicorn.run(main.app, host="127.0.0.1", port=GATEWAY_PORT, log_level="warning")


async def ask(client: httpx.AsyncClient) -> tuple[float, float]:
    """Returns the gateway's own time from its header, and all time that the AI did not use."""
    start = time.perf_counter()
    text, last = "", ""
    async with client.stream("POST", "/v1/chat/completions", json=QUESTION) as r:
        if r.status_code != 200:
            raise ValueError(f"status {r.status_code}")
        async for line in r.aiter_lines():
            if line.startswith("data: "):
                last = line[6:]
                if last != "[DONE]":
                    piece = json.loads(last)
                    if "error" in piece:
                        raise ValueError(piece["error"]["code"])
                    text += piece["choices"][0]["delta"].get("content") or ""
    total = (time.perf_counter() - start) * 1000
    if last != "[DONE]" or text.count("fake ") != PIECES:
        raise ValueError("incomplete answer")
    return float(r.headers["x-tomato-overhead-ms"]), total - float(text.partition("took=")[2])


async def one_run(key: str) -> tuple[list[tuple[float, float]], Counter, float]:
    rows, failures, left = [], Counter(), iter(range(REQUESTS))

    async def customer(client):
        for _ in left:
            try:
                rows.append(await ask(client))
            except (httpx.HTTPError, ValueError) as e:
                failures[str(e) or type(e).__name__] += 1

    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{GATEWAY_PORT}", timeout=60,
        headers={"Authorization": f"Bearer {key}"},
    ) as client:
        start = time.perf_counter()
        await asyncio.gather(*(customer(client) for _ in range(STREAMS)))
        return rows, failures, time.perf_counter() - start


def show(number: int, rows, failures: Counter, seconds: float) -> None:
    print(f"\nRun {number}, FAKE AI: {len(rows)} answered, {failures.total()} failed, {seconds:.1f} s")
    for reason, count in failures.items():
        print(f"  {count} x {reason}")
    for i, name in enumerate(("own time, up to the first piece", "all added time, seen by the customer")):
        values = sorted(row[i] for row in rows)
        if values:
            p95 = values[max(0, round(0.95 * len(values)) - 1)]
            print(f"  {name}: p50 {statistics.median(values):.1f} ms, p95 {p95:.1f} ms")


def wait_until_ready(programs) -> None:
    for port, path in ((FAKE_PORT, "/docs"), (GATEWAY_PORT, "/health")):
        end = time.monotonic() + 30
        while True:
            if any(p.poll() is not None for p in programs):
                raise SystemExit("The gateway or the fake AI stopped.")
            try:
                httpx.get(f"http://127.0.0.1:{port}{path}")
                break
            except httpx.HTTPError:
                if time.monotonic() > end:
                    raise SystemExit("The gateway or the fake AI did not start.") from None
                time.sleep(0.2)


def test_load() -> None:
    name = f"measure-{uuid.uuid4()}"
    key = asyncio.run(create_team(name, rpm=1_000_000))
    command = [sys.executable, "-m", "scripts.load_test"]
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    programs = [
        subprocess.Popen([*command, "fake-ai"], **quiet),
        subprocess.Popen([*command, "gateway", name], **quiet),
    ]
    try:
        wait_until_ready(programs)
        print(f"FAKE AI, cache off, {STREAMS} streams at once, {REQUESTS} requests in each run")
        for number in range(1, RUNS + 1):
            show(number, *asyncio.run(one_run(key)))
    finally:
        for program in programs:
            program.terminate()
            program.wait()
        redis.from_url(settings.redis_url).delete(name)


if __name__ == "__main__":
    if sys.argv[1:] == ["fake-ai"]:
        run_fake_ai()
    elif sys.argv[1:2] == ["gateway"]:
        run_gateway(sys.argv[2])
    else:
        test_load()
