import logging

import httpx
import pytest

from control_plane.admin import PasswordGuard
from gateway.errors import GatewayError
from gateway.main import app
from shared.settings import settings
from tests.fakes import QUESTION, FakeAIs, Site, team_headers

# Every path that changes something, with a body that would work.
CHANGES = {
    ("POST", "/api/prompts/{name}/versions"): {"text": "x"},
    ("POST", "/api/prompts/{name}/promote"): {"version": 1},
    ("POST", "/api/evals/runs"): {},
    ("POST", "/api/teams"): {"name": "new team"},
    ("PATCH", "/api/teams/{team_id}"): {"rpm": 5},
}
OPEN = {
    ("GET", "/health"),
    ("POST", "/v1/chat/completions"),
    ("POST", "/api/demo/chat/completions"),
    ("POST", "/api/refund/chat"),
    ("GET", "/api/refund/orders"),
    ("POST", "/api/eval/team"),
    ("GET", "/api/eval/providers"),
    ("GET", "/api/summary"),
    ("GET", "/api/traces"),
    ("GET", "/api/traces/{trace_id}"),
    ("GET", "/api/prompts"),
    ("GET", "/api/prompts/{name}"),
    ("GET", "/api/evals/runs"),
    ("GET", "/api/evals/runs/{run_id}"),
    ("GET", "/api/teams"),
}


@pytest.fixture
def site(own_database, gateway, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "right-password")
    monkeypatch.setattr(settings, "eval_hooks", True)
    site = Site(gateway)
    site.state.http = FakeAIs().http()
    # The refund agent reaches the same gateway without a network port.
    site.state.agent_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    )
    return site


def real(path):
    return path.format(name="refund-agent", trace_id="x", run_id=1, team_id=1)


def all_paths():
    paths = app.openapi()["paths"]
    return {(method.upper(), path) for path, methods in paths.items() for method in methods}


def test_every_path_is_in_one_of_the_two_lists():
    assert all_paths() == set(CHANGES) | OPEN


@pytest.mark.parametrize("password", ["", "right-password"])
def test_open_paths_never_ask_for_the_password(site, monkeypatch, password):
    monkeypatch.setattr(settings, "admin_password", password)

    def never(*_):
        raise AssertionError("asked for the password")

    monkeypatch.setattr(PasswordGuard, "check", never)
    key = team_headers()
    for method, path in OPEN:
        body = {"message": "hi"} if "refund" in path else QUESTION if "chat" in path else {}
        headers = key if path.startswith("/v1") else {}
        r = site.gateway.request(method, real(path), json=body, headers=headers)
        # An unknown trace or run is a 404, which is not about the password.
        assert r.status_code == (404 if "_id}" in path else 200), path


def test_every_change_needs_the_password(site):
    for (method, path), body in CHANGES.items():
        r = site.gateway.request(method, real(path), json=body)
        assert (r.status_code, r.json()["error"]["code"]) == (401, "password_needed"), path
    wrong = {"X-Admin-Password": "wrong"}
    for (method, path), body in CHANGES.items():
        r = site.gateway.request(method, real(path), json=body, headers=wrong)
        assert (r.status_code, r.json()["error"]["code"]) == (401, "wrong_password"), path
    assert len(site.get("/api/prompts/refund-agent").json()["versions"]) == 2
    assert site.get("/api/evals/runs").json()["runs"] == []

    right = {"X-Admin-Password": "right-password"}
    for (method, path), body in CHANGES.items():
        r = site.gateway.request(method, real(path), json=body, headers=right)
        assert r.status_code == (404 if "team_id" in path else 200), r.text


def test_without_a_password_every_change_is_refused(site, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "")
    for (method, path), body in CHANGES.items():
        for headers in ({}, {"X-Admin-Password": ""}):
            r = site.gateway.request(method, real(path), json=body, headers=headers)
            assert (r.status_code, r.json()["error"]["code"]) == (403, "changes_off")


def test_ten_wrong_tries_a_minute(monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "right")
    now = [0.0]
    guard = PasswordGuard(lambda: now[0])

    def code(given):
        try:
            guard.check(given)
        except GatewayError as e:
            return e.code

    assert [code(None) for _ in range(20)] == ["password_needed"] * 20
    assert [code("wrong") for _ in range(9)] == ["wrong_password"] * 9
    assert code("right") is None
    assert code("wrong") == "wrong_password"
    # Now even the right password must wait, or guessing could go on.
    assert code("wrong") == code("right") == "too_many_tries"
    now[0] = 60
    assert code("right") is None


def test_the_password_is_never_logged_or_returned(site, caplog):
    caplog.set_level(logging.DEBUG)
    texts = []
    for password in ("right-password", "wrong-password"):
        for (method, path), body in CHANGES.items():
            headers = {"X-Admin-Password": password}
            r = site.gateway.request(method, real(path), json=body, headers=headers)
            texts.append(r.text + str(r.headers))
    for text in (*texts, caplog.text):
        assert "right-password" not in text and "wrong-password" not in text
