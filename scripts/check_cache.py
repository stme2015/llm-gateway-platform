"""Six real questions through a running gateway. Uses quota: 4 vectors, 1 AI check, 3 or 4 answers.

Needs the worker too, for the traces.
"""

import asyncio
import json
import time
import uuid

import httpx

from scripts.check_gateway import PATH, URL, show
from scripts.create_team import create_team
from shared.settings import settings

SYSTEM = "You help customers of a food delivery app. Answer in one short sentence."
QUESTION = "Is there a refund for orders under 500 rupees?"
SIMILAR = "Do orders below ₹500 get refunds?"
TRICKY = "Is there a refund for orders under 5000 rupees?"


def ask(client, key: str, question: str, stream: bool = False) -> tuple[str, str, float, str]:
    """Returns the cache word, the answer, the ms and the trace ID."""
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]
    start = time.perf_counter()
    r = client.post(
        PATH, headers={"Authorization": f"Bearer {key}"},
        json={"model": "auto", "messages": messages, "stream": stream},
    )
    ms = (time.perf_counter() - start) * 1000
    if r.status_code != 200:
        print(f"       {r.status_code}: {r.text[:300]}")
        return "", "", ms, ""
    if stream:
        events = [json.loads(e[6:]) for e in r.text.strip().split("\n\n")[:-1]]
        text = "".join(c["delta"].get("content") or "" for e in events for c in e["choices"])
    else:
        text = r.json()["choices"][0]["message"]["content"]
    return r.headers["x-tomato-cache"], text, ms, r.headers["x-tomato-trace-id"]


def run_checks(client) -> bool:
    team, other = f"check-{uuid.uuid4()}", f"check-{uuid.uuid4()}"
    key, other_key = (asyncio.run(create_team(name)) for name in (team, other))
    rows = [
        ("first question", "miss", ask(client, key, QUESTION)),
    ]
    time.sleep(1)  # the answer is saved in the background
    rows += [
        ("same words", "hit", ask(client, key, QUESTION)),
        ("same words, streamed", "hit", ask(client, key, QUESTION, stream=True)),
        ("similar words", "hit", ask(client, key, SIMILAR)),
        ("5000 instead of 500", "miss", ask(client, key, TRICKY)),
        ("another team, same words", "miss", ask(client, other_key, QUESTION)),
    ]
    results = [
        show(name, word == wanted, f"{word}, {ms:.0f} ms, {text!r}")
        for name, wanted, (word, text, ms, _) in rows
    ]
    first = rows[0][2][1]
    same = all(row[2][1] == first for row in rows[1:4])
    results.append(show("hits give the first answer", same, "same text in all three"))

    end = time.monotonic() + settings.worker_seconds + 10
    traces = []
    while len(traces) < len(rows) and time.monotonic() < end:
        time.sleep(3)
        found = [client.get(f"/api/traces/{row[2][3]}") for row in rows]
        traces = [r.json() for r in found if r.status_code == 200]
    words = [t["cache_hit"] for t in traces]
    results.append(
        show("traces", words == [wanted == "hit" for _, wanted, _ in rows], f"cache_hit {words}")
    )
    for trace in traces:
        steps = [f"{t['purpose']} {t['ms']:.0f} ms {t.get('score', '')} {t.get('result') or t['error'] or ''}"
                 for t in trace["tries"]]
        print(f"       Rs {trace['cost_inr']:.6f}, {trace['total_ms']:.0f} ms, own"
              f" {trace['overhead_ms']:.1f} ms: {'; '.join(steps) or 'no AI asked'}")
    print(f"{sum(results)} of {len(results)} checks passed")
    return all(results)


if __name__ == "__main__":
    with httpx.Client(base_url=URL, timeout=60) as http:
        raise SystemExit(0 if run_checks(http) else 1)
