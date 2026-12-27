import asyncio

import pytest

from shared.settings import settings
from tests.fakes import QUESTION, FakeAIs, answer, usage

TEAM = "/api/eval/team"
PROVIDERS = "/api/eval/providers"


@pytest.fixture
def hooks(gateway, monkeypatch):
    monkeypatch.setattr(settings, "eval_hooks", True)
    gateway.app.state.http = FakeAIs().http()
    return gateway


def details(client, key):
    async def read():
        team = await client.app.state.teams.find(f"Bearer {key}")
        topics = await client.app.state.db.fetchval(
            "SELECT blocked_topics FROM teams WHERE id = $1", team["id"]
        )
        return team["rpm"], team["budget_inr"], topics

    return client.portal.call(read)


def test_closed_without_the_flag(gateway, monkeypatch):
    monkeypatch.setattr(settings, "eval_hooks", False)
    assert gateway.post(TEAM, json={}).status_code == 404
    assert gateway.get(PROVIDERS).status_code == 404


def test_flag_is_off_by_default():
    assert type(settings).model_fields["eval_hooks"].default is False


@pytest.mark.parametrize("send", [{}, {"json": {}}, {"json": {"rpm": None, "budget_inr": None}}])
def test_team_without_limits_gets_the_defaults(hooks, send):
    r = hooks.post(TEAM, **send)
    assert r.status_code == 200 and list(r.json()) == ["api_key"]
    assert details(hooks, r.json()["api_key"]) == (120, 50, [])


def test_team_with_limits(hooks):
    body = {"rpm": 2, "budget_inr": 1.5, "blocked_topics": ["politics"]}
    key = hooks.post(TEAM, json=body).json()["api_key"]
    assert details(hooks, key) == (2, 1.5, ["politics"])
    headers = {"Authorization": f"Bearer {key}"}
    codes = [
        hooks.post("/v1/chat/completions", json=QUESTION, headers=headers).status_code
        for _ in range(3)
    ]
    assert codes == [200, 200, 429]


def test_budget_zero_allows_nothing(hooks):
    key = hooks.post(TEAM, json={"budget_inr": 0}).json()["api_key"]
    r = hooks.post(
        "/v1/chat/completions", json=QUESTION, headers={"Authorization": f"Bearer {key}"}
    )
    assert r.status_code == 429 and r.json()["error"]["code"] == "budget_exceeded"


def ask_again_and_again(client, key, times):
    """Sends the same question, and waits each time until its answer could be saved."""

    async def wait_for_saving():
        if client.app.state.cache.tasks:
            await asyncio.wait(client.app.state.cache.tasks)

    replies = []
    for _ in range(times):
        headers = {"Authorization": f"Bearer {key}"}
        replies.append(client.post("/v1/chat/completions", json=QUESTION, headers=headers))
        client.portal.call(wait_for_saving)
    return replies


def test_the_same_question_uses_up_a_small_budget(own_database, hooks, monkeypatch):
    monkeypatch.setattr(settings, "cache", True)
    # One fake answer costs about 0.098 rupees, so the third one passes 0.25.
    ais = FakeAIs(big=answer("fake answer", usage(1000, 1000)))
    hooks.app.state.http = ais.http()
    key = hooks.post(TEAM, json={"budget_inr": 0.25}).json()["api_key"]
    replies = ask_again_and_again(hooks, key, 5)
    assert [r.status_code for r in replies] == [200, 200, 200, 429, 429]
    assert replies[3].json()["error"]["code"] == "budget_exceeded"
    assert {r.headers["x-tomato-cache"] for r in replies} == {"skipped"}
    assert len(ais.requests) == 3


@pytest.mark.parametrize("body", [{}, {"rpm": 50}, {"budget_inr": None}])
def test_the_cache_works_for_a_team_without_budget_inr(own_database, hooks, monkeypatch, body):
    monkeypatch.setattr(settings, "cache", True)
    key = hooks.post(TEAM, json=body).json()["api_key"]
    replies = ask_again_and_again(hooks, key, 3)
    assert [r.headers["x-tomato-cache"] for r in replies] == ["miss", "hit", "hit"]
    assert float(replies[1].headers["x-tomato-cost-inr"]) == 0


@pytest.mark.parametrize(
    "bad, code",
    [
        ({"rpm": 0}, "invalid_rpm"),
        ({"rpm": -5}, "invalid_rpm"),
        ({"rpm": 1.5}, "invalid_rpm"),
        ({"rpm": True}, "invalid_rpm"),
        ({"rpm": 10**20}, "invalid_rpm"),
        ({"budget_inr": -1}, "invalid_budget"),
        ({"budget_inr": "5"}, "invalid_budget"),
        ({"blocked_topics": "politics"}, "invalid_topics"),
        ({"blocked_topics": [1]}, "invalid_topics"),
        ([], "invalid_body"),
    ],
)
def test_wrong_values_are_a_clear_400(hooks, bad, code):
    r = hooks.post(TEAM, json=bad)
    assert r.status_code == 400 and r.json()["error"]["code"] == code


def test_broken_json_and_nan(hooks):
    assert hooks.post(TEAM, content="{").status_code == 400
    assert hooks.post(TEAM, content='{"budget_inr": NaN}').status_code == 400


def test_providers_are_the_chaos_names(hooks, monkeypatch):
    monkeypatch.setattr("gateway.eval_hooks.provider_names", lambda: ["groq", "gemini"])
    assert hooks.get(PROVIDERS).json() == {"providers": ["groq", "gemini"]}
