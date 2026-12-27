import asyncio
import json

import httpx
import pytest

from gateway.prices import cost
from gateway.usage import Usage
from tests.fakes import BIG, GEMINI, QUESTION, FakeAIs, answer, piece, stream, team_headers, usage

PATH = "/v1/chat/completions"
STREAM = {**QUESTION, "stream": True}
COUNT = {"choices": [], "usage": usage(7, 4)}


class Team:
    """Sends questions as a new team and reads what Redis counted for it."""

    def __init__(self, gateway):
        self.gateway = gateway
        self.headers = team_headers()

    def ask(self, body, **by_name):
        self.ais = FakeAIs(**by_name)
        self.gateway.app.state.http = self.ais.http()
        return self.gateway.post(PATH, json=body, headers=self.headers)

    def counted(self):
        async def read():
            state = self.gateway.app.state
            team = await state.teams.find(self.headers["Authorization"])
            keys = await state.redis.keys(f"used:{team['id']}:*")
            held = await state.redis.hlen(f"held:{team['id']}")
            saved = await state.redis.hgetall(keys[0]) if keys else {}
            return int(saved.get(b"tokens", 0)), int(saved.get(b"money", 0)), held

        return self.gateway.portal.call(read)


@pytest.fixture
def team(gateway):
    return Team(gateway)


def test_normal_answer_matches_the_providers_count(team):
    team.ask(QUESTION, big=answer(usage=usage(7, 4)))
    assert team.counted() == (11, cost(BIG.model, 7, 4), 0)


def test_streamed_answer_matches_the_providers_count(team):
    r = team.ask(STREAM, big=stream(piece("a"), piece(finish="stop"), COUNT))
    assert team.counted() == (11, cost(BIG.model, 7, 4), 0)
    assert team.ais.requests[0]["stream_options"] == {"include_usage": True}
    assert "usage" not in r.text


def test_caller_who_asks_gets_the_count_piece(team):
    body = {**STREAM, "stream_options": {"include_usage": True}}
    r = team.ask(body, big=stream(piece("a"), piece(finish="stop"), COUNT))
    assert json.dumps(COUNT) in r.text


def test_growing_totals_are_not_added_together(team):
    steps = [{**piece("a"), "usage": usage(7, n)} for n in (1, 2, 3)]
    team.ask(STREAM, big=stream(*steps, {**piece(finish="stop"), "usage": usage(7, 4)}))
    assert team.counted()[0] == 11


def test_hidden_reasoning_tokens_are_counted():
    u = Usage("m", 0)
    u.read({"usage": usage(10, 5, total=40)})
    assert u.tokens == (10, 30)


def test_empty_try_and_the_answer_are_both_counted(team):
    r = team.ask(
        QUESTION, big=answer("", usage=usage(10, 20)), gemini=answer(usage=usage(7, 4))
    )
    assert r.headers["x-tomato-provider"] == "gemini"
    money = cost(BIG.model, 10, 20) + cost(GEMINI.model, 7, 4)
    assert team.counted() == (41, money, 0)


def test_broken_stream_is_estimated_from_the_text(team):
    r = team.ask(STREAM, big=stream(piece("x" * 300), httpx.ReadError("fake")))
    assert "stream_broken" in r.text
    tokens, money, held = team.counted()
    assert tokens > 100 and money > 0 and held == 0


def test_failed_call_costs_nothing(team):
    names = ("big", "small", "gemini", "sarvam", "gnani")
    r = team.ask(QUESTION, **{name: lambda: httpx.Response(500) for name in names})
    assert r.status_code == 502
    assert team.counted() == (0, 0, 0)


def test_customer_who_leaves_is_still_charged(gateway):
    team = Team(gateway)
    gateway.app.state.http = FakeAIs(big=stream(piece("x" * 300), 5, piece("late"))).http()

    async def leave_early():
        body = json.dumps(STREAM).encode()
        sent = [{"type": "http.request", "body": body}]

        async def receive():
            if sent:
                return sent.pop()
            await asyncio.sleep(0.2)
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": PATH,
            "raw_path": PATH.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"authorization", team.headers["Authorization"].encode())],
        }
        await asyncio.wait_for(gateway.app(scope, receive, send), 3)

    gateway.portal.call(leave_early)
    tokens, money, held = team.counted()
    assert tokens > 100 and money > 0 and held == 0
