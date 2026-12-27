import asyncio
import json
import time
from datetime import timedelta

import httpx
import pytest

from control_plane.evals import start_run
from gateway import main
from gateway.errors import GatewayError
from refund_agent.orders import today
from refund_agent.rules import decide
from shared.settings import settings
from tests.fakes import GEMINI, SMALL, FakeAIs, Site, answer, usage
from worker import evals
from worker.cases import BY_ID, CASES, facts
from worker.main import look_after_evals, move_batch

PASSWORD = {"X-Admin-Password": "test-password"}


@pytest.fixture
def site(own_database, gateway, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "test-password")
    monkeypatch.setattr(settings, "eval_calls_a_minute", 60_000)
    monkeypatch.setattr(settings, "evals_rpm", 1000)
    monkeypatch.setattr(evals, "new_http", lambda: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://gateway"))
    return Site(gateway)


def verdict(decision):
    return answer(json.dumps({"decision": decision, "reason": "fake"}), usage(100, 10))


def start(site, case_ids=None):
    async def begin():
        return await start_run(site.state.db, site.state.redis, None, case_ids)

    return site.gateway.portal.call(begin)


def run(site, run_id, **by_name):
    site.ais = FakeAIs(**by_name)
    site.state.http = site.ais.http()
    return site.gateway.portal.call(evals.run_eval, run_id)


def read(site, run_id):
    return site.get(f"/api/evals/runs/{run_id}").json()


def test_the_cases():
    words = {"refunded": "approve", "refused": "refuse", "waiting_for_human": "human"}
    assert len(CASES) == len(BY_ID) == 15
    for case in CASES:
        assert words[decide(case["order"]).status] == case["expected"], case["id"]
    counts = [sum(c["expected"] == d for c in CASES) for d in ("approve", "refuse", "human")]
    assert counts == [6, 6, 3]
    assert facts(CASES[2]["order"]) == (
        "- Full price: ₹450\n- Due: 3 days ago\n- Delivery: delivered 10 minutes late\n"
        "- Problem: missing item: Garlic Bread (₹130)"
    )


def test_a_full_run(site):
    run_id = site.gateway.post("/api/evals/runs", json={}, headers=PASSWORD).json()["id"]
    waiting = set()
    site.gateway.portal.call(move_batch, site.state.redis, waiting)
    assert waiting == {run_id} and read(site, run_id)["status"] == "waiting"

    assert run(site, run_id, small=verdict("approve"), gemini=verdict("refuse"))
    data = read(site, run_id)
    assert (data["status"], data["calls_done"], data["calls_total"]) == ("done", 60, 60)
    assert len(site.ais.requests) == 60 and len(data["results"]) == 60
    # 6 of the 15 cases are "approve" and 6 are "refuse".
    assert len(data["pairs"]) == 4
    for pair in data["pairs"]:
        assert (pair["correct"], pair["wrong"], pair["errors"]) == (6, 9, 0)
        assert pair["accuracy"] == 0.4 and pair["p50_ms"] > 0
    site.save()
    traces = site.get(f"/api/traces?session=eval-{run_id}&limit=100").json()["traces"]
    assert len(traces) == 60 and {t["team"] for t in traces} == {"evals"}
    assert {(t["prompt"], t["prompt_version"]) for t in traces} == {
        ("refund-check", 1), ("refund-check", 2)
    }
    spent = sum(p["cost_inr"] for p in data["pairs"])
    assert spent == pytest.approx(sum(t["cost_inr"] for t in traces)) and spent > 0
    assert {r["trace_id"] for r in data["results"]} == {t["id"] for t in traces}


def test_the_ai_gets_the_message_and_the_facts_but_not_the_answer(site):
    run_id = start(site, [15])
    run(site, run_id, small=verdict("human"), gemini=verdict("human"))
    system, question = site.ais.requests[0]["messages"]
    assert "- Full price: ₹501" in system["content"] and "61 minutes" in system["content"]
    assert question == {"role": "user", "content": BY_ID[15]["message"]}
    assert "expected" not in json.dumps(site.ais.requests)


def test_an_error_is_not_a_wrong_answer_and_no_other_model_is_asked(site):
    run_id = start(site, [1, 11])
    run(site, run_id, small=lambda: httpx.Response(500), gemini=verdict("approve"))
    assert set(site.ais.models) == {SMALL.model, GEMINI.model}
    pairs = {(p["model"], p["version"]): p for p in read(site, run_id)["pairs"]}
    for version in (1, 2):
        bad, good = pairs[(SMALL.model, version)], pairs[(GEMINI.model, version)]
        assert (bad["correct"], bad["wrong"], bad["errors"]) == (0, 0, 2)
        assert bad["accuracy"] is None and bad["p50_ms"] is None
        assert (good["correct"], good["wrong"], good["errors"]) == (1, 1, 0)
        assert good["accuracy"] == 0.5
    failed = [r for r in read(site, run_id)["results"] if r["outcome"] == "error"]
    assert {r["error"] for r in failed} == {"provider_error"}


def test_without_fallback_only_the_named_model_is_asked(site):
    body = {"model": GEMINI.model, "messages": [{"role": "user", "content": "x"}]}
    bad = lambda: httpx.Response(401)  # noqa: E731
    assert site.ask({**body, "fallback": False}, gemini=bad).status_code == 502
    assert set(site.ais.models) == {GEMINI.model}
    assert "fallback" not in site.ais.requests[0]
    assert site.ask(body, gemini=bad).status_code == 200
    assert site.ask({**body, "fallback": "no"}).status_code == 400


def test_a_run_continues_after_a_restart(site):
    run_id = start(site, [1, 2, 3])
    left = [verdict("approve") for _ in range(3)]

    async def stop_after_three():
        if not left:
            await asyncio.sleep(60)
        return left.pop()

    async def crash():
        site.state.http = FakeAIs(small=stop_after_three, gemini=stop_after_three).http()
        job = asyncio.create_task(evals.run_eval(run_id))
        while await site.state.db.fetchval("SELECT count(*) FROM eval_results") < 3:
            await asyncio.sleep(0.02)
        # A second worker leaves this run alone.
        assert await evals.run_eval(run_id) is False
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        return await evals.unfinished_runs()

    assert site.gateway.portal.call(crash) == [run_id]
    assert run(site, run_id, small=verdict("approve"), gemini=verdict("approve"))
    assert len(site.ais.requests) == 12 - 3
    data = read(site, run_id)
    assert data["status"] == "done" and sum(p["correct"] for p in data["pairs"]) == 12


def test_the_worker_starts_a_run_again_after_a_problem(monkeypatch):
    results = [RuntimeError("fake"), False, True]

    async def fake_run(run_id):
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr("worker.main.run_eval", fake_run)

    async def test():
        waiting, jobs = {5}, {}
        for _ in range(4):
            look_after_evals(waiting, jobs)
            await asyncio.sleep(0.01)
        return waiting, results

    assert asyncio.run(test()) == (set(), [])


def test_calls_are_paced_for_each_model(site, monkeypatch):
    monkeypatch.setattr(settings, "eval_calls_a_minute", 120)
    assert type(settings).model_fields["eval_calls_a_minute"].default == 8
    sent = {SMALL.model: [], GEMINI.model: []}
    real_post = evals.post

    async def post(http, headers, body):
        sent[body["model"]].append(time.monotonic())
        return await real_post(http, headers, body)

    monkeypatch.setattr(evals, "post", post)
    run(site, start(site, [1, 2]), small=verdict("approve"), gemini=verdict("approve"))
    for calls in sent.values():
        gaps = [b - a for a, b in zip(calls, calls[1:])]
        assert len(calls) == 4 and min(gaps) > 0.45
    # The two models run side by side.
    assert abs(sent[SMALL.model][0] - sent[GEMINI.model][0]) < 0.4


def test_two_runs_a_day_and_one_at_a_time(site, monkeypatch):
    def begin():
        r = site.gateway.post("/api/evals/runs", json={}, headers=PASSWORD)
        return r.json().get("id") or r.json()["error"]["code"]

    def finish():
        site.gateway.portal.call(site.state.db.execute, "UPDATE eval_runs SET status = 'done'")

    assert isinstance(begin(), int) and begin() == "run_in_progress"
    finish()
    assert isinstance(begin(), int)
    finish()
    assert begin() == "too_many_runs"
    tomorrow = today() + timedelta(days=1)
    monkeypatch.setattr("control_plane.evals.today", lambda: tomorrow)
    assert isinstance(begin(), int)


def test_ten_starts_at_once_give_one_run(site):
    async def many():
        jobs = [start_run(site.state.db, site.state.redis) for _ in range(10)]
        return await asyncio.gather(*jobs, return_exceptions=True)

    results = site.gateway.portal.call(many)
    assert sum(isinstance(r, int) for r in results) == 1
    assert all(r.code == "run_in_progress" for r in results if isinstance(r, GatewayError))


def test_wrong_versions(site):
    for versions in ([1], [1, 1], [1, 9], "x", ["1", "2"]):
        r = site.gateway.post("/api/evals/runs", json={"versions": versions}, headers=PASSWORD)
        assert r.status_code == 400
    assert site.get("/api/evals/runs/5").status_code == 404
