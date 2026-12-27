import asyncio
import json
import time

import httpx
import pytest
import redis.asyncio as redis

from gateway import traces as traces_module
from gateway.prices import cost
from gateway.traces import AnswerText, Trace, Traces, shorten
from shared.settings import settings
from tests.fakes import (
    ALL, BIG, GEMINI, QUESTION, SMALL, Site, answer, piece, stream, team_headers, usage,
)

STREAM = {**QUESTION, "stream": True}
NOTHING_LISTENS = "redis://127.0.0.1:1"


@pytest.fixture
def site(own_database, gateway):
    return Site(gateway)


def says(text, **extra):
    return {"model": "auto", "messages": [{"role": "user", "content": text}], **extra}


def test_a_normal_answer(site):
    headers = team_headers("cheapest", **{"X-Tomato-Session": "chat-7"})
    r = site.ask(says("Where is ORD-101?"), headers, small=answer("On the way", usage(7, 4)))
    t = site.last()
    assert t["id"] == r.headers["x-tomato-trace-id"]
    assert (t["policy"], t["provider"], t["model"]) == ("cheapest", "groq", SMALL.model)
    assert (t["input_tokens"], t["output_tokens"]) == (7, 4)
    assert t["cost_inr"] == cost(SMALL.model, 7, 4) / 1_000_000
    assert (t["status"], t["error"], t["fallback"], t["cache_hit"]) == (200, None, False, None)
    assert (t["question"], t["answer"]) == ("Where is ORD-101?", "On the way")
    assert t["session"] == "chat-7" and t["team"].startswith("test-")
    assert t["overhead_ms"] == pytest.approx(float(r.headers["x-tomato-overhead-ms"]), abs=0.1)
    assert t["total_ms"] >= t["overhead_ms"] and "limits" in t["overhead_parts"]
    [only] = t["tries"]
    assert only["error"] is None and only["purpose"] == "answer" and only["ms"] > 0


def test_each_try_and_why_it_failed(site):
    site.ask(big=lambda: httpx.Response(429))
    t = site.last()
    assert [(x["model"], x["error"]) for x in t["tries"]] == [
        (BIG.model, "groq answered with 429."),
        (BIG.model, "groq answered with 429."),
        (GEMINI.model, None),
    ]
    assert t["fallback"] is True and t["provider"] == "gemini"


def test_chaos_shows_why_an_ai_was_skipped(site):
    site.ask(headers=team_headers(**{"X-Tomato-Chaos": "fail-provider=groq"}))
    t = site.last()
    assert [x["error"] for x in t["tries"]] == ["skipped: chaos header"] * 2 + [None]
    health = {h["model"]: h for h in site.get("/api/summary").json()["ai_health"] }
    assert all(h["failures"] == 0 for h in health.values())


def test_a_stream_is_saved_when_it_ends(site):
    count = {"choices": [], "usage": usage(7, 4)}
    pieces = [piece("Hel"), 0.2, piece("lo"), piece(finish="stop"), count]
    site.ask(STREAM, big=stream(*pieces))
    t = site.last()
    assert (t["stream"], t["answer"], t["error"]) == (True, "Hello", None)
    assert (t["input_tokens"], t["output_tokens"]) == (7, 4)
    assert t["total_ms"] > 200 > t["overhead_ms"]


def test_a_broken_stream_is_an_error(site):
    site.ask(STREAM, big=stream(piece("Hel"), httpx.ReadError("fake")))
    t = site.last()
    assert (t["status"], t["error"], t["answer"]) == (200, "stream_broken", "Hel")
    assert t["tries"][-1]["error"] == "stopped in the middle of the answer"
    assert site.get("/api/summary").json()["errors"] == 1


def test_a_tool_call_is_shown_as_the_answer(site):
    call = {"id": "c1", "function": {"name": "find_order", "arguments": '{"phone": "9876543210"}'}}
    site.ask(big=answer(None, tool_calls=[call]))
    assert site.last()["answer"] == 'find_order({"phone": "[PHONE]"})'


def test_a_streamed_tool_call_is_put_together():
    text = AnswerText()
    for part in ({"name": "find", "arguments": ""}, {"arguments": '{"a"'}, {"arguments": ": 1}"}):
        text.add(piece(tool_calls=[{"index": 0, "function": part}]))
    assert text.short() == 'find({"a": 1})'


def test_topic_check_and_repair_are_listed(site):
    headers = team_headers(limits={"blocked_topics": ["politics"]})
    wanted = {"type": "json_object"}
    left = [answer("[]"), answer("{}")]
    site.ask(says("vote?", response_format=wanted), headers,
             small=answer("no"), big=lambda: left.pop(0))
    t = site.last()
    assert [x["purpose"] for x in t["tries"]] == ["topic check", "answer", "repair"]
    assert t["tries"][1]["error"] == "the answer did not fit the JSON schema"


def test_a_refusal_is_saved_and_a_wrong_key_is_not(site):
    headers = team_headers(limits={"blocked_topics": ["politics"]})
    site.ask(says("politics"), headers)
    site.ask(headers={"Authorization": "Bearer tmt_wrong"})
    site.save()
    [t] = site.get("/api/traces").json()["traces"]
    assert (t["status"], t["error"], t["provider"]) == (400, "blocked_topic", None)


def test_nothing_private_is_in_a_trace(site):
    secrets = ["9876543210", "a@b.in", "ABCDE1234F", "nau aath"]
    headers = team_headers(**{"X-Tomato-Session": "a@b.in"})
    key = headers["Authorization"].split()[1]
    spoken = "nau aath saat chhe paanch char teen do ek shunya"
    site.ask(says(f"9876543210 {spoken}"), headers, big=answer(f"PAN ABCDE1234F, a@b.in, {spoken}"))
    pieces = [piece("call 98765"), piece("43210"), piece(finish="stop")]
    site.ask({**STREAM, "messages": says("a@b.in")["messages"]}, headers, big=stream(*pieces))
    site.gateway.portal.call(site.state.traces.list.join)

    in_redis = str(site.gateway.portal.call(site.state.redis.xrange, settings.trace_stream))
    site.save()
    listed = site.get("/api/traces")
    pages = [listed.text, site.get("/api/summary").text]
    pages += [site.get(f"/api/traces/{t['id']}").text for t in listed.json()["traces"]]
    assert "PAN [PAN], [EMAIL], [PHONE]" in pages[-1] and "call [PHONE]" in pages[-2]
    for text in (in_redis, *pages):
        assert "[EMAIL]" in text or text is pages[1]
        for secret in (*secrets, key, "tmt_"):
            assert secret not in text


@pytest.mark.parametrize("secret", ["9876543210", "nau aath saat chhe paanch char teen do ek zero"])
def test_a_detail_cut_in_half_is_not_shown(secret):
    for size in range(1900, 2010, 3):
        # Many details shrink the text, so the first cut could come close to the last one.
        start = ("9876543210 " * 200)[: size - 1] + " "
        assert not any(part in shorten(start + secret + " x" * 200) for part in ("98", "nau"))
    assert shorten("a" * 290 + " " + secret) == "a" * 290 + " [PHONE]"
    assert len(shorten("b " * 5000)) == 300


def test_letters_that_postgres_refuses(site):
    site.ask(big=answer("zero \0 half \ud800 end".encode("utf-16", "surrogatepass").decode("utf-16", "replace")))
    assert site.last()["answer"].startswith("zero  half")


def test_customer_does_not_wait_when_redis_is_stopped(site):
    async def use_stopped_redis():
        site.state.traces.redis = redis.from_url(NOTHING_LISTENS, socket_connect_timeout=0.2)

    works = site.state.traces.redis
    site.gateway.portal.call(use_stopped_redis)
    for _ in range(3):
        start = time.perf_counter()
        assert site.ask().status_code == 200
        assert time.perf_counter() - start < 1
    site.state.traces.redis = works
    # Nothing was lost: the traces arrive when Redis is back.
    site.save()
    assert len(site.get("/api/traces").json()["traces"]) == 3


def test_customer_does_not_wait_when_redis_is_slow(site):
    class SlowPipe:
        async def __aenter__(self):
            await asyncio.sleep(60)

        async def __aexit__(self, *_):
            pass

    class SlowRedis:
        def pipeline(self, **_):
            return SlowPipe()

    site.state.traces.redis = SlowRedis()
    start = time.perf_counter()
    assert site.ask().status_code == 200
    assert time.perf_counter() - start < 1


def test_a_full_list_drops_and_counts(monkeypatch):
    monkeypatch.setattr(settings, "trace_list_length", 2)
    sent = []

    async def test():
        traces = Traces(None)

        async def send(entries):
            sent.extend(entries)

        monkeypatch.setattr(traces, "_send", send)
        for i in range(5):
            traces.add(Trace(str(i), team_id=1))
        assert traces.dropped == 3
        await traces.stop()
        assert traces.dropped == 0

    asyncio.run(test())
    assert [json.loads(e["trace"])["id"] for e in sent[:-1]] == ["0", "1"]
    assert json.loads(sent[-1]["dropped"])["count"] == 3


def test_a_problem_in_a_trace_never_reaches_the_customer(site, monkeypatch):
    def broken(*_):
        raise RuntimeError("fake")

    monkeypatch.setattr(traces_module, "cost", broken)
    assert site.ask().status_code == 200
    assert site.state.traces.dropped == 1


def test_summary_without_data_has_no_numbers(site):
    s = site.get("/api/summary").json()
    assert s["requests"] == 0 and s["spend_by_team"] == [] and s["dropped_traces"] == 0
    for name in ("error_rate", "p50_ms", "p95_ms", "overhead_p95_ms", "cache_hit_rate"):
        assert s[name] is None
    assert [h["average_ms"] for h in s["ai_health"]] == [None] * len(s["ai_health"])


def test_summary_matches_the_requests(site, monkeypatch):
    monkeypatch.setattr("control_plane.traces.ready_providers", lambda: ALL)
    one, two = team_headers(), team_headers(limits={"rpm": 1})
    good = answer(usage=usage(100, 50))
    for _ in range(3):
        site.ask(headers=one, big=good)
    site.ask(headers=two, big=good)
    site.ask(headers=two, big=good)  # over the rate limit
    names = ("big", "small", "gemini", "sarvam", "gnani")
    site.ask(headers=one, **{name: lambda: httpx.Response(401) for name in names})
    site.save()

    s = site.get("/api/summary").json()
    assert (s["requests"], s["errors"], s["refused"]) == (6, 1, 1)
    assert s["error_rate"] == round(1 / 6, 4)
    price = cost(BIG.model, 100, 50) / 1_000_000
    assert [(t["requests"], t["tokens"]) for t in s["spend_by_team"]] == [(4, 450), (2, 150)]
    assert [t["spend_inr"] for t in s["spend_by_team"]] == pytest.approx([3 * price, price])

    times = sorted(t["total_ms"] for t in site.get("/api/traces?status=ok").json()["traces"])
    assert len(times) == 4
    assert s["p50_ms"] == pytest.approx((times[1] + times[2]) / 2, abs=0.1)
    assert times[2] <= s["p95_ms"] <= times[3]
    big = next(h for h in s["ai_health"] if h["model"] == BIG.model)
    assert (big["tries"], big["failures"], big["state"]) == (5, 1, "ready")


def test_health_shows_a_resting_ai(site, monkeypatch):
    monkeypatch.setattr("control_plane.traces.ready_providers", lambda: [BIG])
    for _ in range(3):
        site.state.breakers[BIG.model].failure()
    [health] = site.get("/api/summary").json()["ai_health"]
    assert health["state"] == "resting" and 25 <= health["rest_seconds"] <= 30


def test_filters_and_pages(site):
    one = team_headers(**{"X-Tomato-Session": "s1"})
    two = team_headers(limits={"rpm": 1})
    site.ask(headers=one)
    site.ask(headers=one, big=lambda: httpx.Response(401))  # gemini answers
    site.ask(headers=two)
    site.ask(headers=two)  # refused
    site.save()

    def found(query):
        r = site.get(f"/api/traces?{query}")
        assert r.status_code == 200
        return len(r.json()["traces"])

    team = site.get("/api/traces?session=s1").json()["traces"][0]["team"]
    assert found("") == 4
    assert found(f"team={team}") == 2 and found("team=nobody") == 0
    assert found("session=s1") == 2
    assert found("provider=gemini") == 1 and found("provider=groq") == 2
    assert found("status=ok") == 3 and found("status=refused") == 1 and found("status=error") == 0
    assert found("fallback=true") == 1 and found("fallback=false") == 2
    assert found("status=ok&provider=groq&session=s1") == 1

    first = site.get("/api/traces?limit=3").json()
    second = site.get(f"/api/traces?limit=3&before={first['next']}").json()
    numbers = [t["number"] for t in first["traces"] + second["traces"]]
    assert len(numbers) == 4 and numbers == sorted(numbers, reverse=True)
    assert second["next"] is None


def test_wrong_questions_get_clear_errors(site):
    assert site.get("/api/traces/unknown").status_code == 404
    assert site.get("/api/traces?status=x").status_code == 422
    assert site.get("/api/traces?limit=1000").status_code == 422
    assert site.get("/api/summary?hours=0").status_code == 422
