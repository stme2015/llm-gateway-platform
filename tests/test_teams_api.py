import pytest

from shared.settings import settings
from tests.fakes import Site, answer, usage

PASSWORD = {"X-Admin-Password": "test-password"}


@pytest.fixture
def site(own_database, gateway, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "test-password")
    monkeypatch.setattr(settings, "team_memory_seconds", 0)
    return Site(gateway)


def create(site, **body):
    return site.gateway.post("/api/teams", json=body, headers=PASSWORD)


def change(site, team_id, **body):
    return site.gateway.patch(f"/api/teams/{team_id}", json=body, headers=PASSWORD)


def test_a_new_team_works_and_its_key_is_shown_once(site):
    r = create(site, name="Search", policy="cheapest", rpm=5, budget_inr=2.5,
               token_budget=1000, blocked_topics=["politics"])
    key = r.json()["api_key"]
    assert site.ask(headers={"Authorization": f"Bearer {key}"},
                    small=answer("no", usage(10, 5)), ).status_code == 200
    site.save()
    listed = site.get("/api/teams")
    team = next(t for t in listed.json()["teams"] if t["name"] == "Search")
    assert (team["policy"], team["rpm"], team["budget_inr"]) == ("cheapest", 5, 2.5)
    assert (team["token_budget"], team["blocked_topics"]) == (1000, ["politics"])
    assert team["this_month"]["requests"] == 1 and team["this_month"]["tokens"] == 30
    assert team["this_month"]["spend_inr"] > 0
    assert key not in listed.text and "tmt_" not in listed.text and "hash" not in listed.text


def test_changing_a_team(site):
    made = create(site, name="Search").json()
    headers = {"Authorization": f"Bearer {made['api_key']}"}
    assert site.ask(headers=headers).status_code == 200
    r = change(site, made["id"], budget_inr=0, policy="fastest")
    assert (r.json()["budget_inr"], r.json()["policy"], r.json()["rpm"]) == (0, "fastest", 60)
    assert site.ask(headers=headers).json()["error"]["code"] == "budget_exceeded"
    # null removes a limit, and a field that is not sent stays as it is.
    r = change(site, made["id"], budget_inr=None, rpm=1)
    assert (r.json()["budget_inr"], r.json()["policy"], r.json()["rpm"]) == (None, "fastest", 1)
    assert site.ask(headers=headers).json()["error"]["code"] == "rate_limit_exceeded"


def test_wrong_values_are_a_400(site):
    wrong = [
        {"policy": "best"}, {"rpm": 0}, {"rpm": True}, {"rpm": None}, {"token_budget": -1},
        {"token_budget": 1.5}, {"budget_inr": -1}, {"budget_inr": "5"},
        {"blocked_topics": "x"}, {"blocked_topics": [" "]}, {"policy": []},
    ]
    assert [create(site, name="x", **body).status_code for body in wrong] == [400] * len(wrong)
    assert [create(site, name=n).status_code for n in ("", " ", "x" * 61, 5)] == [400] * 4
    assert create(site, name="x").status_code == 200
    assert create(site, name="x").status_code == 409
    assert change(site, 1).status_code == 400 and change(site, 1, rpm=5).status_code == 404


def test_pages(site):
    for i in range(4):
        create(site, name=f"t{i}")
    first = site.get("/api/teams?limit=3").json()
    second = site.get(f"/api/teams?limit=3&before={first['next']}").json()
    names = [t["name"] for t in first["teams"] + second["teams"]]
    assert names == ["t3", "t2", "t1", "t0", "demo"] and second["next"] is None


def test_a_changed_demo_limit_stays_after_a_restart(site):
    from gateway import main

    [demo] = site.get("/api/teams").json()["teams"]
    change(site, demo["id"], rpm=7)
    site.gateway.portal.call(main.start_demo_team, site.state.db)
    [demo] = site.get("/api/teams").json()["teams"]
    assert demo["rpm"] == 7
