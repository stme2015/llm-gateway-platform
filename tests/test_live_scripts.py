"""Runs the two scripts for the live site against our own gateway with fake AIs."""

import json
import threading
import time

import httpx
import pytest

from gateway import main
from scripts import check_live, send_questions
from shared.settings import settings
from tests.fakes import answer, piece, save_traces, stream, usage
from tests.test_cache import CacheAIs, fake_vector


def big(body):
    """A fake gpt-oss-120b: streams, calls tools, and repeats the last message."""
    if body.get("stream"):
        return stream(piece("one "), piece("two"), piece(finish="stop"))
    last = body["messages"][-1]
    names = [t["function"]["name"] for t in body.get("tools") or []]
    if names and last["role"] == "user":
        order = next((w.strip(".") for w in last["content"].split() if "ORD-" in w), "42")
        name = "give_refund" if "give_refund" in names else "find_order"
        function = {"name": name, "arguments": json.dumps({"order_id": order})}
        return answer(None, usage(10, 5), tool_calls=[
            {"id": "c1", "type": "function", "function": function}
        ])
    return answer(f"fake: {last['content']}", usage(100, 50))


class LiveAIs(CacheAIs):
    async def __call__(self, request):
        reply = await super().__call__(request)
        body = json.loads(request.content)
        return big(body) if body["model"] == settings.groq_model else reply


@pytest.fixture
def site(own_database, gateway, monkeypatch):
    monkeypatch.setattr(settings, "eval_hooks", True)
    monkeypatch.setattr(settings, "cache", True)
    names = ["groq", "gemini", "sarvam", "gnani"]
    monkeypatch.setattr("gateway.eval_hooks.provider_names", lambda: names)
    same = {
        "Is there a refund for orders under 500 rupees?": fake_vector(1.0),
        "Do orders below ₹500 get refunds?": fake_vector(1.0),
        "Is there a refund for orders under 5000 rupees?": fake_vector(1.0),
        "How do I change my delivery address?": fake_vector(0.0, 1.0),
        "How can I update the address for delivery?": fake_vector(0.0, 1.0),
    }
    others = [q for _, q, _ in send_questions.QUESTIONS if q not in same]
    for i, question in enumerate(others):
        same[question] = fake_vector(*[0.0] * (i + 2), 1.0)
    gateway.ais = LiveAIs(same, small=answer("yes", usage(20, 1)))
    gateway.app.state.http = gateway.ais.http()

    async def use_app():
        gateway.app.state.agent_http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://gateway"
        )

    gateway.portal.call(use_app)
    stop = threading.Event()

    def worker():
        while not stop.is_set():
            gateway.portal.call(save_traces, gateway.app.state.redis)
            time.sleep(0.1)

    thread = threading.Thread(target=worker)
    thread.start()
    yield gateway
    stop.set()
    thread.join()


def test_check_live_passes_and_counts_its_calls(site, capsys):
    checks = check_live.Checks(site, pause=0)
    ok = checks.run_all()
    print(capsys.readouterr().out)
    assert ok and len(checks.results) == 19
    saved = check_live.read_traces(site, checks.trace_ids)
    assert check_live.ai_calls(saved) == len(site.ais.asked) == 15


def test_check_live_notices_a_broken_site(site, monkeypatch):
    monkeypatch.setattr(settings, "eval_hooks", False)
    checks = check_live.Checks(site, pause=0)
    assert checks.run_all() is False
    # Only the wrong key can still be checked without a team.
    assert sum(checks.results) == 1


def test_send_questions(site, capsys):
    assert len(send_questions.QUESTIONS) + len(send_questions.REFUNDS) == 25
    sender = send_questions.Sender(site, pause=0.05)
    sender.send_all()
    ok = sender.report()
    text = capsys.readouterr().out
    print(text)
    assert ok and "phone number in a trace: no" in text
    assert "cache: 5 answers from memory" in text
    assert f"real AI calls: {len(site.ais.asked)}\n" in text
