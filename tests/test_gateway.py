import asyncio
import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway import main
from gateway.providers import Provider
from scripts.create_team import create_team

QUESTION = {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture
def client(monkeypatch):
    fake = Provider("testai", "http://testai", "provider-secret", "real-model")
    monkeypatch.setattr(main, "ready_providers", lambda: [fake])
    with TestClient(main.app) as c:
        yield c


def use_ai(client, handler):
    client.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))


def headers():
    key = asyncio.run(create_team(f"test-{uuid.uuid4()}"))
    return {"Authorization": f"Bearer {key}"}


def test_no_key_is_refused(client):
    assert client.post("/v1/chat/completions", json=QUESTION).status_code == 401


def test_wrong_key_is_refused(client):
    r = client.post("/v1/chat/completions", json=QUESTION, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_good_key_gets_the_answer(client):
    seen = {}

    def ai(request):
        seen["model"] = json.loads(request.content)["model"]
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

    use_ai(client, ai)
    r = client.post("/v1/chat/completions", json=QUESTION, headers=headers())
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "hello"
    assert seen == {"model": "real-model", "auth": "Bearer provider-secret"}


def test_missing_messages(client):
    r = client.post("/v1/chat/completions", json={"model": "auto"}, headers=headers())
    assert r.status_code == 400


def test_ai_failure_is_a_clear_error(client):
    use_ai(client, lambda request: httpx.Response(500))
    r = client.post("/v1/chat/completions", json=QUESTION, headers=headers())
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "provider_error"


def test_stream_is_always_sent_to_the_provider():
    provider = Provider("testai", "http://testai", "k", "m", {"X-Extra": "1"})
    assert provider.body({"messages": []})["stream"] is False
    assert provider.headers() == {"Authorization": "Bearer k", "X-Extra": "1"}
