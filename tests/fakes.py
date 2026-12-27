"""Fake AIs for tests. Nothing in here talks to a real provider."""

import asyncio
import json
import uuid
from collections import defaultdict

import httpx

from gateway.breaker import Breaker
from gateway.calls import Call
from gateway.providers import Provider
from gateway.routing import Times
from scripts.create_team import create_team
from shared.settings import settings
from worker.main import move_batch

BIG = Provider(
    "groq", "http://groq", "k", settings.groq_model, reasoning_effort="medium"
)
SMALL = Provider(
    "groq", "http://groq", "k", settings.groq_small_model, reasoning_effort="low"
)
GEMINI = Provider("gemini", "http://gemini", "k", settings.gemini_model)
SARVAM = Provider("sarvam", "http://sarvam", "k", settings.sarvam_model)
GNANI = Provider("gnani", "http://gnani", "k", settings.gnani_model)
ALL = [BIG, SMALL, GEMINI, SARVAM, GNANI]

QUESTION = {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}


def answer(text="fake answer", usage=None, **extra):
    message = {"role": "assistant", "content": text, **extra}
    data = {"choices": [{"message": message, "finish_reason": "stop"}]}
    return httpx.Response(200, json={**data, "usage": usage} if usage else data)


def usage(prompt, completion, total=None):
    total = prompt + completion if total is None else total
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def piece(text=None, finish=None, **extra):
    delta = {"content": text, **extra}
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def stream(*steps, done=True):
    """Each step is a piece to send, a number of seconds to wait, or an error to raise."""

    async def lines():
        for step in steps:
            if isinstance(step, (int, float)):
                await asyncio.sleep(step)
            elif isinstance(step, Exception):
                raise step
            else:
                yield f"data: {json.dumps(step)}\n\n".encode()
        if done:
            yield b"data: [DONE]\n\n"

    return httpx.Response(200, content=lines())


class FakeAIs:
    """Answers by model name and remembers every request it received."""

    def __init__(self, **by_name):
        # A key is a provider name, or "big" / "small" for the two Groq models.
        self.by_name = by_name
        self.requests = []

    @property
    def models(self):
        return [r["model"] for r in self.requests]

    async def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        name = {BIG.model: "big", SMALL.model: "small"}.get(body["model"], request.url.host)
        reply = self.by_name.get(name, answer)
        reply = reply() if callable(reply) else reply
        if asyncio.iscoroutine(reply):
            reply = await reply
        if isinstance(reply, Exception):
            raise reply
        return reply

    def http(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self), timeout=None)


def new_call(ais, request=QUESTION, breakers=None):
    breakers = defaultdict(Breaker) if breakers is None else breakers
    return Call(ais.http(), breakers, Times(), request)


def team_headers(policy="best_quality", limits=None, **extra):
    key = asyncio.run(create_team(f"test-{uuid.uuid4()}", policy, **(limits or {})))
    return {"Authorization": f"Bearer {key}", **extra}


async def save_traces(connection):
    """Runs the worker until the stream is empty."""
    while await move_batch(connection):
        pass


class Site:
    """Sends questions, lets the worker save the traces, and reads the API paths."""

    def __init__(self, gateway):
        self.gateway = gateway
        self.state = gateway.app.state

    def ask(self, body=QUESTION, headers=None, **by_name):
        self.ais = FakeAIs(**by_name)
        self.state.http = self.ais.http()
        headers = team_headers() if headers is None else headers
        return self.gateway.post("/v1/chat/completions", json=body, headers=headers)

    def save(self):
        self.gateway.portal.call(self.state.traces.list.join)
        self.gateway.portal.call(save_traces, self.state.redis)

    def get(self, path):
        return self.gateway.get(path)

    def last(self):
        """Saves everything, then returns the full newest trace."""
        self.save()
        newest = self.get("/api/traces").json()["traces"][0]
        return self.get(f"/api/traces/{newest['id']}").json()
