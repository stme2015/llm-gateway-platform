import asyncio
import time

import httpx
import pytest

from gateway import providers
from gateway.calls import GatewayError
from shared.settings import settings
from tests.fakes import (
    ALL, BIG, GEMINI, GNANI, QUESTION, SARVAM, SMALL, FakeAIs, answer, new_call, team_headers,
)


def run(ais, order, **kwargs):
    call = new_call(ais)
    return asyncio.run(call.run(order, **kwargs)), call


@pytest.mark.parametrize("status", [429, 500, 503])
def test_retries_once_then_switches(status):
    ais = FakeAIs(big=lambda: httpx.Response(status))
    result, _ = run(ais, [BIG, GEMINI])
    assert result.provider == GEMINI
    assert ais.models == [BIG.model, BIG.model, GEMINI.model]


def test_retry_can_succeed_on_the_same_ai():
    replies = [httpx.Response(500), answer()]
    result, _ = run(FakeAIs(big=lambda: replies.pop(0)), [BIG, GEMINI])
    assert result.provider == BIG


def test_cannot_connect_switches():
    ais = FakeAIs(big=httpx.ConnectError("fake"))
    assert run(ais, [BIG, GEMINI])[0].provider == GEMINI
    assert len(ais.requests) == 3


def test_long_retry_after_switches_at_once():
    ais = FakeAIs(big=httpx.Response(429, headers={"Retry-After": "30"}))
    assert run(ais, [BIG, GEMINI])[0].provider == GEMINI
    assert ais.models == [BIG.model, GEMINI.model]


def test_slow_ai_is_left_without_a_retry(monkeypatch):
    monkeypatch.setattr(settings, "try_seconds", 0.1)
    ais = FakeAIs(big=lambda: asyncio.sleep(5))
    result, call = run(ais, [BIG, GEMINI])
    assert result.provider == GEMINI
    assert ais.models == [BIG.model, GEMINI.model]
    assert call.breakers[BIG.model].failures == 1


def test_total_time_limit(monkeypatch):
    monkeypatch.setattr(settings, "try_seconds", 0.2)
    monkeypatch.setattr(settings, "total_seconds", 0.3)
    slow = lambda: asyncio.sleep(5)
    ais = FakeAIs(big=slow, gemini=slow, sarvam=slow)
    call = new_call(ais)
    start = time.perf_counter()
    with pytest.raises(GatewayError) as e:
        asyncio.run(call.run([BIG, GEMINI, SARVAM]))
    assert e.value.status == 504
    assert time.perf_counter() - start < 1
    assert ais.models == [BIG.model, GEMINI.model]
    # Gemini was given less than a full try, so its breaker must not count this.
    assert call.breakers[GEMINI.model].failures == 0


@pytest.mark.parametrize("reply", [answer(""), answer("  \n"), answer(None, reasoning="hmm")])
def test_empty_answer_switches(reply):
    ais = FakeAIs(big=reply)
    result, call = run(ais, [BIG, GEMINI])
    assert result.provider == GEMINI
    assert ais.models == [BIG.model, GEMINI.model]
    assert call.breakers[BIG.model].failures == 0


@pytest.mark.parametrize("status", [401, 403, 404, 413])
def test_errors_a_retry_cannot_fix_switch_at_once(status):
    ais = FakeAIs(big=httpx.Response(status))
    assert run(ais, [BIG, GEMINI])[0].provider == GEMINI
    assert ais.models == [BIG.model, GEMINI.model]


def test_bad_request_stops_at_once():
    ais = FakeAIs(big=httpx.Response(400, json={"error": {"message": "bad tools"}}))
    with pytest.raises(GatewayError) as e:
        run(ais, [BIG, GEMINI])
    assert e.value.status == 400 and "bad tools" in e.value.message
    assert ais.models == [BIG.model]


@pytest.mark.parametrize(
    "first, name, code",
    [(GNANI, "gnani", "content_filter"), (BIG, "big", "tool_use_failed")],
)
def test_400_about_the_provider_switches(first, name, code):
    ais = FakeAIs(**{name: httpx.Response(400, json={"error": {"code": code}})})
    assert run(ais, [first, GEMINI])[0].provider == GEMINI
    assert ais.models == [first.model, GEMINI.model]


def test_content_filter_from_another_ai_is_still_a_bad_request():
    ais = FakeAIs(sarvam=httpx.Response(400, json={"error": {"code": "content_filter"}}))
    with pytest.raises(GatewayError):
        run(ais, [SARVAM, GEMINI])


def test_chaos_turns_off_both_groq_models_and_leaves_the_breaker_alone():
    ais = FakeAIs()
    result, call = run(ais, [BIG, SMALL, GEMINI], chaos="groq")
    assert result.provider == GEMINI
    assert ais.models == [GEMINI.model]
    assert call.breakers[BIG.model].failures == call.breakers[SMALL.model].failures == 0


def test_everything_fails():
    ais = FakeAIs(big=lambda: httpx.Response(500), gemini=lambda: httpx.Response(500))
    with pytest.raises(GatewayError) as e:
        run(ais, [BIG, GEMINI])
    assert e.value.status == 502


def test_response_headers(gateway):
    gateway.app.state.http = FakeAIs().http()
    r = gateway.post("/v1/chat/completions", json=QUESTION, headers=team_headers())
    assert r.status_code == 200
    assert r.headers["x-tomato-provider"] == "groq"
    assert r.headers["x-tomato-model"] == BIG.model
    assert r.headers["x-tomato-fallback"] == "false"
    assert len(r.headers["x-tomato-trace-id"]) == 32
    assert float(r.headers["x-tomato-overhead-ms"]) >= 0


def test_overhead_leaves_out_the_time_spent_waiting(gateway):
    async def slow():
        await asyncio.sleep(0.5)
        return answer()

    gateway.app.state.http = FakeAIs(big=slow).http()
    r = gateway.post("/v1/chat/completions", json=QUESTION, headers=team_headers())
    assert float(r.headers["x-tomato-overhead-ms"]) < 400


def test_chaos_header(gateway):
    gateway.app.state.http = FakeAIs().http()
    headers = team_headers(**{"X-Tomato-Chaos": "fail-provider=groq"})
    r = gateway.post("/v1/chat/completions", json=QUESTION, headers=headers)
    assert r.status_code == 200
    assert r.headers["x-tomato-provider"] == "gemini"
    assert r.headers["x-tomato-fallback"] == "true"


def test_errors_have_a_trace_id(gateway):
    r = gateway.post("/v1/chat/completions", json=QUESTION)
    assert r.status_code == 401 and r.headers["x-tomato-trace-id"]


@pytest.mark.parametrize(
    "bad", [{"messages": "hi"}, {"messages": ["hi"]}, {**QUESTION, "model": []},
            {"messages": [{"role": "assistant", "tool_calls": "x"}]}],
)
def test_malformed_input_is_a_400(gateway, bad):
    r = gateway.post("/v1/chat/completions", json=bad, headers=team_headers())
    assert r.status_code == 400


def test_nan_is_not_json(gateway):
    r = gateway.post(
        "/v1/chat/completions",
        content='{"messages": [{"role": "user", "content": "hi"}], "temperature": NaN}',
        headers=team_headers(),
    )
    assert r.status_code == 400


def test_time_of_each_part_adds_up_to_the_overhead(gateway):
    gateway.app.state.http = FakeAIs().http()
    r = gateway.post("/v1/chat/completions", json=QUESTION, headers=team_headers())
    parts = dict(p.split(";dur=") for p in r.headers["server-timing"].split(", "))
    assert set(parts) == {
        "key", "reading", "hiding", "checking", "choosing", "limits", "build", "cleaning", "other"
    }
    total = sum(float(ms) for ms in parts.values())
    assert total == pytest.approx(float(r.headers["x-tomato-overhead-ms"]), abs=0.15)


def test_health_lists_each_name_once(gateway, monkeypatch):
    monkeypatch.setattr(providers, "ready_providers", lambda: ALL)
    assert [p.name for p in ALL].count("groq") == 2
    names = gateway.get("/health").json()["providers"]
    assert names == ["groq", "gemini", "sarvam", "gnani"]


def test_health_needs_no_database_and_no_redis(gateway):
    state = gateway.app.state
    saved = dict(state._state)
    try:
        for name in ("db", "redis", "teams", "limits"):
            setattr(state, name, None)
        assert gateway.get("/health").status_code == 200
    finally:
        state._state.update(saved)
