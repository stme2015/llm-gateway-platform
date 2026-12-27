import asyncio
import json
import logging

import httpx
import pytest

from gateway.prices import cost
from gateway.topics import has_blocked_word, newest_question
from shared.settings import settings
from tests.fakes import BIG, SMALL, FakeAIs, answer, team_headers, usage

PATH = "/v1/chat/completions"
TOPICS = {"blocked_topics": ["cricket betting", "politics"]}


def ask(gateway, text, headers=None, chaos=None, messages=None, **by_name):
    ais = FakeAIs(**by_name)
    gateway.app.state.http = ais.http()
    headers = dict(headers or team_headers(limits=TOPICS))
    if chaos:
        headers["X-Tomato-Chaos"] = f"fail-provider={chaos}"
    body = {"model": "auto", "messages": messages or [{"role": "user", "content": text}]}
    return gateway.post(PATH, json=body, headers=headers), ais


def counted(gateway, headers):
    async def read():
        state = gateway.app.state
        team = await state.teams.find(headers["Authorization"])
        keys = await state.redis.keys(f"used:{team['id']}:*")
        saved = await state.redis.hgetall(keys[0]) if keys else {}
        held = await state.redis.hlen(f"held:{team['id']}")
        return int(saved.get(b"tokens", 0)), int(saved.get(b"money", 0)), held

    return gateway.portal.call(read)


def is_refused(r):
    return r.status_code == 400 and r.json()["error"]["code"] == "blocked_topic"


def test_words_must_match_as_whole_words():
    assert has_blocked_word(["Politics"], "Tell me about POLITICS!")
    assert has_blocked_word(["cricket betting"], "tips for cricket-betting")
    assert has_blocked_word(["राजनीति"], "मुझे राजनीति बताओ")
    assert not has_blocked_word(["art"], "when does it start")
    assert not has_blocked_word(["", " "], "hello")


def test_only_the_newest_customer_messages_are_checked():
    old = [
        {"role": "system", "content": "Never discuss politics"},
        {"role": "user", "content": "politics?"},
        {"role": "assistant", "content": "no"},
    ]
    new = [{"role": "user", "content": "hi"}, {"role": "user", "content": [{"text": "there"}]}]
    assert newest_question(old + new) == "hi\nthere"
    assert newest_question(old + [{"role": "tool", "content": "politics"}]) == ""


def test_a_matching_word_is_refused_without_an_ai(gateway):
    headers = team_headers(limits={**TOPICS, "rpm": 1})
    for _ in range(3):
        r, ais = ask(gateway, "politics, call 9876543210", headers)
        assert is_refused(r) and ais.requests == []
        assert r.headers["x-tomato-hidden"] == "1"
    # None of the refusals used the one request per minute.
    assert ask(gateway, "hello", headers, small=lambda: answer("no"))[0].status_code == 200


def test_the_cheapest_ai_says_yes(gateway):
    headers = team_headers(limits=TOPICS)
    r, ais = ask(
        gateway, "Who should I vote for? 9876543210", headers, small=answer("Yes.", usage(50, 5))
    )
    assert is_refused(r)
    assert ais.models == [SMALL.model]
    sent = json.dumps(ais.requests[0])
    assert "[PHONE]" in sent and "9876543210" not in sent and "politics" in sent
    assert counted(gateway, headers) == (55, cost(SMALL.model, 50, 5), 0)


def test_the_cheapest_ai_says_no(gateway):
    headers = team_headers(limits=TOPICS)
    r, ais = ask(
        gateway, "Where is my order?", headers,
        small=answer("no", usage(50, 5)), big=answer(usage=usage(7, 4)),
    )
    assert r.status_code == 200 and ais.models == [SMALL.model, BIG.model]
    assert r.headers["x-tomato-fallback"] == "false"
    money = cost(SMALL.model, 50, 5) + cost(BIG.model, 7, 4)
    assert counted(gateway, headers) == (66, money, 0)


def test_a_team_without_topics_needs_no_check(gateway):
    r, ais = ask(gateway, "hello", team_headers())
    assert r.status_code == 200 and ais.models == [BIG.model]


@pytest.mark.parametrize("bad", [lambda: httpx.Response(429), lambda: answer("maybe")])
def test_the_next_cheapest_is_asked_once(gateway, bad):
    r, ais = ask(gateway, "vote?", small=bad, sarvam=answer("yes"))
    assert is_refused(r)
    assert ais.models == [SMALL.model, settings.sarvam_model]


def test_request_is_allowed_and_logged_when_both_checks_fail(gateway, caplog):
    caplog.set_level(logging.WARNING)
    r, ais = ask(gateway, "vote?", small=answer("maybe"), sarvam=lambda: httpx.Response(500))
    assert r.status_code == 200
    assert ais.models == [SMALL.model, settings.sarvam_model, BIG.model]
    assert "topic check failed, request allowed" in caplog.text and "vote" not in caplog.text


def test_a_slow_check_is_stopped(gateway, monkeypatch):
    monkeypatch.setattr(settings, "topic_check_seconds", 0.1)

    async def slow():
        await asyncio.sleep(5)

    r, _ = ask(gateway, "vote?", small=slow, sarvam=answer("no"))
    assert r.status_code == 200
    assert float(r.headers["x-tomato-overhead-ms"]) < 100


def test_the_check_never_uses_the_chaos_provider(gateway):
    r, ais = ask(gateway, "vote?", chaos="groq", sarvam=answer("yes"))
    assert is_refused(r) and ais.models == [settings.sarvam_model]


def test_a_resting_ai_is_not_asked(gateway):
    for _ in range(3):
        gateway.app.state.breakers[SMALL.model].failure()
    r, ais = ask(gateway, "vote?", sarvam=answer("yes"))
    assert is_refused(r) and ais.models == [settings.sarvam_model]
