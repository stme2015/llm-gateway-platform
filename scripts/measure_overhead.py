"""Measures the gateway's own time with a FAKE AI. No provider is called."""

import asyncio
import statistics
import threading
import time
import uuid

import httpx
import redis
import uvicorn

from gateway import main
from gateway.providers import Provider
from scripts.create_team import create_team
from shared.settings import settings

PORT = 8009
FAKE_AI = Provider("fake", "http://fake-ai", "none", "fake-model")
FAKE_REPLY = {
    "choices": [{"message": {"content": "This answer is fake."}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}
QUESTION = {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}
# Name, number of requests, pause between them, seconds a team is remembered.
ROUNDS = [
    ("no pause, key from database", 90, 0, 0),
    ("1.5 s pause, key from database", 15, 1.5, 0),
    ("no pause, key remembered", 90, 0, 10),
    ("1.5 s pause, key remembered", 15, 1.5, 10),
]


async def fake_ai(request):
    await asyncio.sleep(0.02)
    return httpx.Response(200, json=FAKE_REPLY)


def show(name: str, rows: list[dict[str, float]]) -> None:
    print(f"\nFAKE AI, {name}: {len(rows)} requests, times in ms")
    print(f"{'part':<10}{'typical':>9}{'p95':>9}{'worst':>9}")
    for part in rows[0]:
        values = sorted(row[part] for row in rows)
        p95 = values[max(0, round(0.95 * len(values)) - 1)]
        print(f"{part:<10}{statistics.median(values):>9.1f}{p95:>9.1f}{values[-1]:>9.1f}")


def run_round(client: httpx.Client, count: int, pause: float) -> list[dict[str, float]]:
    rows = []
    for _ in range(count):
        time.sleep(pause)
        r = client.post("/v1/chat/completions", json=QUESTION)
        r.raise_for_status()
        parts = (p.split(";dur=") for p in r.headers["server-timing"].split(", "))
        total = float(r.headers["x-tomato-overhead-ms"])
        rows.append({"total": total, **{name: float(ms) for name, ms in parts}})
    return rows


if __name__ == "__main__":
    key = asyncio.run(create_team(f"measure-{uuid.uuid4()}", rpm=100_000))
    # Fake answers must never reach the real traces.
    settings.trace_stream = f"measure-{uuid.uuid4()}"
    # A new demo key would break a gateway that runs on this computer.
    settings.demo_team = f"measure-{uuid.uuid4()}"
    # All questions are the same, and an answer from memory would skip most of the work.
    settings.cache = False
    main.ready_providers = lambda: [FAKE_AI]
    server = uvicorn.Server(
        uvicorn.Config(main.app, host="127.0.0.1", port=PORT, log_level="warning")
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    main.log.setLevel("WARNING")
    main.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(fake_ai))
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{PORT}", headers={"Authorization": f"Bearer {key}"}
        ) as client:
            for name, count, pause, memory in ROUNDS:
                settings.team_memory_seconds = memory
                show(name, run_round(client, count, pause))
    finally:
        server.should_exit = True
        thread.join()
        redis.from_url(settings.redis_url).delete(settings.trace_stream)
