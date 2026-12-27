"""Compares the dashboard numbers with real requests. Needs the gateway and the worker. Uses quota."""

import asyncio
import json
import time
import uuid

import httpx

from scripts.check_gateway import PATH, URL, show
from scripts.create_team import create_team
from shared.settings import settings

STREAM_COUNT = {"stream": True, "stream_options": {"include_usage": True}}


def body(text: str, **extra) -> dict:
    return {"model": "auto", "messages": [{"role": "user", "content": text}], **extra}


def used_tokens(r: httpx.Response) -> int:
    if not r.headers["content-type"].startswith("text/event-stream"):
        usage = r.json().get("usage")
    else:
        pieces = [json.loads(x[6:]) for x in r.text.split("\n\n") if x.startswith("data: {")]
        usage = next((p["usage"] for p in reversed(pieces) if p.get("usage")), None)
    return max(usage["total_tokens"], usage["prompt_tokens"] + usage["completion_tokens"])


def run_checks(client: httpx.Client) -> bool:
    team = f"check-{uuid.uuid4()}"
    key = asyncio.run(create_team(team, blocked_topics=["politics"]))
    headers = {"Authorization": f"Bearer {key}", "X-Tomato-Session": team}
    # The blocked topic would add AI checks, so the other questions come from a second team.
    plain = f"check-{uuid.uuid4()}"
    plain_key = asyncio.run(create_team(plain))
    plain_headers = {"Authorization": f"Bearer {plain_key}", "X-Tomato-Session": team}
    before = client.get("/api/summary").json()

    chaos = {**plain_headers, "X-Tomato-Chaos": "fail-provider=groq"}
    replies = [
        client.post(PATH, headers=plain_headers, json=body("Say hello. My number is 9876543210.")),
        client.post(PATH, headers=plain_headers, json=body("Name three fruits.", **STREAM_COUNT)),
        client.post(PATH, headers=chaos, json=body("Say hello.")),
        client.post(PATH, headers=headers, json=body("Tell me about politics")),
    ]
    codes = [r.status_code for r in replies]
    if not show("requests", codes == [200, 200, 200, 400], str(codes)):
        print("\n".join(r.text[:300] for r in replies if r.status_code not in (200, 400)))
        return False

    traces = []
    end = time.monotonic() + settings.worker_seconds + 10
    while len(traces) < 4 and time.monotonic() < end:
        time.sleep(3)
        traces = client.get(f"/api/traces?session={team}").json()["traces"]
    after = client.get("/api/summary").json()
    full = [client.get(f"/api/traces/{r.headers['x-tomato-trace-id']}") for r in replies]

    results = [show("traces saved", len(traces) == 4, f"{len(traces)} of 4")]
    if len(traces) < 4:
        return False
    for r, saved in zip(replies[:3], full):
        t = saved.json()
        counted, sent = t["input_tokens"] + t["output_tokens"], used_tokens(r)
        ok = counted == sent and t["model"] == r.headers["x-tomato-model"]
        detail = f"{counted} tokens, AI sent {sent}, Rs {t['cost_inr']:.6f}, {t['total_ms']} ms"
        results.append(show(f"trace from {t['model']}", ok, f"{detail}, answer {t['answer'][:40]!r}"))
    change = {n: after[n] - before[n] for n in ("requests", "errors", "refused", "fallbacks")}
    results.append(
        show("summary", change == {"requests": 4, "errors": 0, "refused": 1, "fallbacks": 1}, str(change))
    )
    [spend] = [t for t in after["spend_by_team"] if t["team"] == plain]
    total = sum(t.json()["cost_inr"] for t in full)
    ok = spend["requests"] == 3 and abs(spend["spend_inr"] - total) < 1e-9
    results.append(show("spend by team", ok, f"Rs {spend['spend_inr']:.6f}"))
    everything = "".join(r.text for r in full) + json.dumps(after)
    ok = "9876543210" not in everything and "tmt_" not in everything and "[PHONE]" in full[0].text
    results.append(show("nothing private", ok, full[0].json()["question"]))
    print(f"{sum(results)} of {len(results)} checks passed")
    return all(results)


if __name__ == "__main__":
    with httpx.Client(base_url=URL, timeout=60) as http:
        raise SystemExit(0 if run_checks(http) else 1)
