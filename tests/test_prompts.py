import asyncio

import asyncpg
import pytest

from gateway.errors import GatewayError
from gateway.prompts import Prompts, fill
from shared.settings import settings
from tests.fakes import QUESTION, FakeAIs, answer, team_headers
from tests.test_refund_agent import say, tool, site  # noqa: F401

PASSWORD = {"X-Admin-Password": "test-password"}


@pytest.fixture(autouse=True)
def password(monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "test-password")


def save(site, name, text):
    r = site.gateway.post(f"/api/prompts/{name}/versions", json={"text": text}, headers=PASSWORD)
    assert r.status_code == 200, r.text
    return r.json()["version"]


def promote(site, name, version):
    return site.gateway.post(
        f"/api/prompts/{name}/promote", json={"version": version}, headers=PASSWORD
    )


def ask(site, prompt, **body):
    r = site.ask({**QUESTION, "prompt": prompt, **body}, headers=site.headers)
    return r, site.ais.requests[0]["messages"][0] if site.ais.requests else None


@pytest.fixture
def shop(site):
    site.headers = team_headers()
    return site


def test_variables_are_filled_in_one_pass():
    assert fill("Hi {{name}}, {{ n }} left", {"name": "{{n}}", "n": 2}) == "Hi {{n}}, 2 left"
    with pytest.raises(GatewayError) as e:
        fill("{{b}} {{a}}", {})
    assert "a, b" in e.value.message and e.value.code == "missing_variable"


def test_the_prompt_becomes_the_system_message(shop):
    version = save(shop, "greeting", "Be kind to {{name}}.")
    wish = {"name": "greeting", "version": version, "variables": {"name": "Asha a@b.in"}}
    r, system = ask(shop, wish)
    assert r.status_code == 200 and r.headers["x-tomato-prompt"] == "greeting@1"
    assert system == {"role": "system", "content": "Be kind to Asha [EMAIL]."}
    assert "prompt" not in shop.ais.requests[0] and r.headers["x-tomato-hidden"] == "1"
    trace = shop.last()
    assert (trace["prompt"], trace["prompt_version"]) == ("greeting", 1)


@pytest.mark.parametrize("memory", [0, 10])
def test_promoting_works_without_a_restart(shop, monkeypatch, memory):
    monkeypatch.setattr(settings, "prompt_memory_seconds", memory)
    now = [100.0]
    shop.state.prompts.clock = lambda: now[0]
    save(shop, "greeting", "one")
    save(shop, "greeting", "two")
    assert ask(shop, {"name": "greeting"})[0].json()["error"]["code"] == "unknown_prompt"
    for version, text in ((1, "one"), (2, "two"), (1, "one")):
        assert promote(shop, "greeting", version).json() == {"name": "greeting", "live": version}
        now[0] += 10.1
        assert ask(shop, {"name": "greeting"})[1]["content"] == text


def test_wrong_prompt_fields_are_a_400(shop):
    wrong = [
        ("text", "invalid_prompt"),
        ({}, "invalid_prompt"),
        ({"name": "x", "version": "1"}, "invalid_prompt"),
        ({"name": "x", "version": True}, "invalid_prompt"),
        ({"name": "x", "variables": {"a": []}}, "invalid_prompt"),
        ({"name": "nothing"}, "unknown_prompt"),
        ({"name": "refund-check", "version": 99}, "unknown_prompt"),
        ({"name": "refund-check"}, "missing_variable"),
    ]
    for wish, code in wrong:
        r, _ = ask(shop, wish)
        assert (r.status_code, r.json()["error"]["code"]) == (400, code)
        assert shop.ais.requests == []


def test_a_saved_version_never_changes(shop):
    save(shop, "greeting", "one")
    for sql in (
        "UPDATE prompts SET text = 'x' WHERE name = 'greeting'",
        "DELETE FROM prompts WHERE name = 'greeting'",
    ):
        with pytest.raises(asyncpg.PostgresError, match="cannot be changed"):
            shop.gateway.portal.call(shop.state.db.execute, sql)
    # Saving the same name again makes a new version.
    assert save(shop, "greeting", "two") == 2
    versions = shop.get("/api/prompts/greeting").json()["versions"]
    assert [(v["version"], v["text"], v["live"]) for v in versions] == [
        (2, "two", False), (1, "one", False)
    ]


def test_two_saves_at_once_get_two_versions(own_database):
    from control_plane.prompts import save_version

    class FakeRequest:
        def __init__(self, db, text):
            self.app = type("App", (), {"state": type("State", (), {"db": db})})
            self.text = text

        async def body(self):
            return b"x"

        async def json(self):
            return {"text": self.text}

    async def test():
        async with asyncpg.create_pool(settings.database_url, min_size=5) as db:
            saved = await asyncio.gather(
                *(save_version(FakeRequest(db, str(i)), "busy") for i in range(10))
            )
            return sorted(s["version"] for s in saved)

    assert asyncio.run(test()) == list(range(1, 11))


def test_seeded_prompts(shop):
    found = {p["name"]: p for p in shop.get("/api/prompts").json()["prompts"]}
    assert (found["refund-agent"]["live"], found["refund-agent"]["newest"]) == (2, 2)
    assert (found["refund-check"]["live"], found["refund-check"]["newest"]) == (1, 2)
    newest, first = shop.get("/api/prompts/refund-agent").json()["versions"]
    assert "Never promise a message, a call" in newest["text"]
    assert "Never promise" not in first["text"]
    assert shop.get("/api/prompts/refund-check").json()["versions"][0]["variables"] == ["order"]


def test_wrong_saves_and_promotions(shop):
    def post(path, body):
        return shop.gateway.post(f"/api/prompts/{path}", json=body, headers=PASSWORD).status_code

    assert post("Bad_Name/versions", {"text": "x"}) == 400
    assert [post("a/versions", b) for b in ({}, {"text": " "}, {"text": "x" * 10_001})] == [400] * 3
    assert post("refund-agent/promote", {"version": 99}) == 404
    assert post("refund-agent/promote", {"version": "1"}) == 400
    # Nothing would fill in this variable, so the agent would stop working.
    save(shop, "refund-agent", "Hello {{name}}")
    assert post("refund-agent/promote", {"version": 3}) == 400
    assert shop.get("/api/prompts/nothing").status_code == 404


def test_the_refund_agent_uses_the_live_version(shop):
    shop.state.prompts.clock = lambda: 0
    r = say(shop, "hi", [answer("hello")])
    assert r.json()["steps"][0]["prompt"] == "refund-agent@2"
    promote(shop, "refund-agent", 1)
    shop.state.prompts.saved.clear()
    assert say(shop, "hi", [answer("hello")]).json()["steps"][0]["prompt"] == "refund-agent@1"


def test_a_reply_keeps_its_version_when_another_is_promoted(shop, monkeypatch):
    monkeypatch.setattr(settings, "prompt_memory_seconds", 0)
    left = [tool("find_order"), answer("done")]

    async def reply():
        if len(left) == 1:
            await shop.state.db.execute("UPDATE prompt_labels SET version = 1")
        return left.pop(0)

    shop.state.http = FakeAIs(big=reply).http()
    # The label moves while the second AI call is running, and a third call follows.
    left.insert(1, tool("find_order", number=2))
    r = shop.gateway.post("/api/refund/chat", json={"message": "x"})
    assert [s["prompt"] for s in r.json()["steps"]] == ["refund-agent@2"] * 3
