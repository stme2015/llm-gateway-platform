import asyncio
import json
from collections import defaultdict

import httpx
import pytest

from gateway.breaker import MAX_FAILURES, Breaker
from gateway.main import StreamReply
from gateway.traces import Trace
from shared.settings import settings
from tests.fakes import BIG, GEMINI, QUESTION, FakeAIs, new_call, piece, stream, team_headers

ASK = {**QUESTION, "stream": True}


def ask(gateway, **by_name):
    ais = FakeAIs(**{"gemini": lambda: stream(piece("backup"), piece(finish="stop")), **by_name})
    gateway.app.state.http = ais.http()
    r = gateway.post("/v1/chat/completions", json=ASK, headers=team_headers())
    lines = [line[6:] for line in r.text.splitlines() if line.startswith("data: ")]
    pieces = [json.loads(line) for line in lines if line != "[DONE]"]
    text = "".join(
        c["delta"].get("content") or "" for p in pieces for c in p.get("choices", [])
    )
    return r, ais, pieces, text, lines[-1] if lines else None


def test_pieces_arrive_in_order(gateway):
    r, _, _, text, last = ask(
        gateway, big=stream(piece("a"), piece("b"), piece("₹"), piece(finish="stop"))
    )
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["x-tomato-provider"] == "groq"
    assert text == "ab₹" and last == "[DONE]"
    assert gateway.app.state.breakers[BIG.model].failures == 0


def test_reasoning_is_never_sent(gateway):
    r, _, pieces, text, _ = ask(
        gateway,
        big=stream(
            piece("", role="assistant"),
            piece(reasoning="secret", channel="analysis"),
            piece("yes", reasoning_content="secret"),
            piece(finish="stop"),
        ),
    )
    assert text == "yes" and "secret" not in r.text and "analysis" not in r.text
    assert len(pieces) == 3


@pytest.mark.parametrize(
    "bad",
    [
        lambda: httpx.Response(500),
        lambda: httpx.Response(429),
        lambda: stream(piece("", role="assistant"), httpx.ReadError("fake")),
        lambda: stream(piece(reasoning="hmm"), piece(finish="length")),
        lambda: stream({"error": {"message": "fake"}}),
        lambda: stream(done=False),
    ],
)
def test_failure_before_the_first_piece_switches(gateway, bad):
    r, _, _, text, last = ask(gateway, big=bad)
    assert r.status_code == 200 and text == "backup" and last == "[DONE]"
    assert r.headers["x-tomato-provider"] == "gemini"
    assert r.headers["x-tomato-fallback"] == "true"


@pytest.mark.parametrize(
    "bad",
    [
        lambda: stream(piece("half"), httpx.ReadError("fake")),
        lambda: stream(piece("half"), {"error": {"message": "fake"}}),
        lambda: stream(piece("half"), done=False),
    ],
)
def test_failure_after_the_first_piece_is_a_clear_error(gateway, bad):
    _, ais, pieces, text, last = ask(gateway, big=bad)
    assert text == "half" and last != "[DONE]"
    assert pieces[-1]["error"]["code"] == "stream_broken"
    assert ais.models == [BIG.model]
    assert gateway.app.state.breakers[BIG.model].failures == 1


def test_slow_first_piece_switches(gateway, monkeypatch):
    monkeypatch.setattr(settings, "try_seconds", 0.2)
    _, ais, _, text, _ = ask(gateway, big=lambda: stream(5, piece("late")))
    assert text == "backup" and ais.models == [BIG.model, GEMINI.model]


def test_long_answer_is_not_cut(gateway, monkeypatch):
    monkeypatch.setattr(settings, "try_seconds", 0.3)
    monkeypatch.setattr(settings, "total_seconds", 0.3)
    steps = [step for _ in range(8) for step in (piece("x"), 0.1)]
    _, _, _, text, last = ask(gateway, big=stream(*steps, piece(finish="stop")))
    assert text == "x" * 8 and last == "[DONE]"


def test_silent_stream_is_stopped(gateway, monkeypatch):
    monkeypatch.setattr(settings, "stream_gap_seconds", 0.2)
    _, _, pieces, text, _ = ask(gateway, big=stream(piece("half"), 5, piece("late")))
    assert text == "half" and pieces[-1]["error"]["code"] == "stream_broken"


class FakeLimits:
    def __init__(self):
        self.settled = []

    async def settle(self, hold, usages):
        self.settled.append((hold, usages))


class FakeTraces:
    def __init__(self, saved):
        self.add = saved.append


def test_customer_leaving_closes_the_provider_connection():
    breakers = defaultdict(Breaker)
    for _ in range(MAX_FAILURES):
        breakers[BIG.model].failure()
    breakers[BIG.model].rest_until = 0
    ais = FakeAIs(big=stream(piece("a"), 5, piece("b")))

    async def leave_early():
        call = new_call(ais, ASK, breakers)
        answer = await call.run([BIG])
        assert breakers[BIG.model].tester is call

        async def send(message):
            pass

        async def receive():
            await asyncio.sleep(0.1)
            return {"type": "http.disconnect"}

        scope = {"type": "http", "asgi": {"spec_version": "2.0"}}
        limits = FakeLimits()
        saved = []
        reply = StreamReply(call, answer, limits, "hold", Trace("t1"), FakeTraces(saved))
        await asyncio.wait_for(reply(scope, receive, send), 2)
        assert limits.settled == [("hold", call.usages)]
        assert [(t.id, t.error) for t in saved] == [("t1", "customer_left")]
        return answer

    answer = asyncio.run(leave_early())
    assert answer.response.is_closed
    assert breakers[BIG.model].tester is None
