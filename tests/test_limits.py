import asyncio
import uuid
from decimal import Decimal

import httpx
import pytest
import redis.asyncio as redis

from gateway import limits as limits_module
from gateway.errors import GatewayError
from gateway.limits import Limits
from gateway.usage import Usage
from shared.settings import settings
from tests.fakes import BIG, QUESTION, FakeAIs, answer, team_headers, usage

PATH = "/v1/chat/completions"


def new_team(rpm=1000, tokens=None, money=None):
    # Random ids keep the Redis keys of each test apart.
    return {
        "id": uuid.uuid4().hex,
        "key_id": uuid.uuid4().hex,
        "rpm": rpm,
        "token_budget": tokens,
        "budget_inr": None if money is None else Decimal(str(money)),
    }


def used(tokens):
    return [Usage(BIG.model, 0, input_tokens=tokens, reported=True)]


def with_limits(test):
    async def run():
        connection = redis.from_url(settings.redis_url)
        try:
            return await test(Limits(connection))
        finally:
            await connection.aclose()

    return asyncio.run(run())


async def ask(limits, team, max_tokens=90):
    # 30 bytes are guessed as 10 tokens, so the whole guess is 100 tokens by default.
    return await limits.reserve(team, {"max_tokens": max_tokens}, 30, BIG.model)


async def refused(limits, team, **kwargs):
    with pytest.raises(GatewayError) as e:
        await ask(limits, team, **kwargs)
    assert e.value.status == 429
    return e.value


def test_fifty_at_once_cannot_pass_a_budget_for_a_few():
    async def test(limits):
        team = new_team(tokens=300)
        results = await asyncio.gather(
            *(ask(limits, team) for _ in range(50)), return_exceptions=True
        )
        assert sum(not isinstance(r, Exception) for r in results) == 3
        assert all(r.code == "budget_exceeded" for r in results if isinstance(r, Exception))

    with_limits(test)


def test_fifty_at_once_cannot_pass_a_rupee_budget():
    async def test(limits):
        # The guess costs 10 * 31.02 + 90 * 66.74 = 6317 millionths of a rupee.
        team = new_team(money=0.02)
        results = await asyncio.gather(
            *(ask(limits, team) for _ in range(50)), return_exceptions=True
        )
        assert sum(not isinstance(r, Exception) for r in results) == 3

    with_limits(test)


def test_fifty_at_once_cannot_pass_the_rate_limit():
    async def test(limits):
        team = new_team(rpm=5)
        results = await asyncio.gather(
            *(ask(limits, team) for _ in range(50)), return_exceptions=True
        )
        assert sum(not isinstance(r, Exception) for r in results) == 5

    with_limits(test)


def test_rejected_requests_do_not_count():
    async def test(limits):
        team = new_team(rpm=2, tokens=100)
        hold = await ask(limits, team)
        for _ in range(5):
            assert (await refused(limits, team)).code == "budget_exceeded"
        await limits.settle(hold, [])
        # Only one of the two requests per minute was used by all of the above.
        await limits.settle(await ask(limits, team), [])
        assert (await refused(limits, team)).code == "rate_limit_exceeded"

    with_limits(test)


def test_a_failed_call_gives_the_budget_back():
    async def test(limits):
        team = new_team(tokens=100)
        for _ in range(3):
            await limits.settle(await ask(limits, team), [])

    with_limits(test)


def test_real_use_replaces_the_guess():
    async def test(limits):
        team = new_team(tokens=250)
        await limits.settle(await ask(limits, team), used(20))
        first, second = await ask(limits, team), await ask(limits, team)  # 20 + 100 + 100
        await refused(limits, team)
        await limits.settle(first, used(115))
        await limits.settle(second, used(115))
        await refused(limits, team)

    with_limits(test)


@pytest.mark.parametrize("budget", [{"tokens": 0}, {"money": 0}])
def test_zero_means_nothing_is_allowed(budget):
    async def test(limits):
        error = await refused(limits, new_team(**budget))
        assert error.code == "budget_exceeded"

    with_limits(test)


def test_empty_means_no_limit():
    async def test(limits):
        await asyncio.gather(*(ask(limits, new_team(), 10**9) for _ in range(5)))

    with_limits(test)


def test_a_big_guess_may_run_alone_but_not_beside_another():
    async def test(limits):
        team = new_team(tokens=50)
        hold = await ask(limits, team)
        await refused(limits, team)
        await limits.settle(hold, used(10))
        await ask(limits, team)

    with_limits(test)


def test_new_month_starts_at_zero(monkeypatch):
    async def test(limits):
        team = new_team(tokens=100)
        await limits.settle(await ask(limits, team), used(100))
        await refused(limits, team)
        monkeypatch.setattr(limits_module, "this_month", lambda: "2099-01")
        await ask(limits, team)

    with_limits(test)


def test_teams_do_not_share_a_budget():
    async def test(limits):
        first = new_team(tokens=100)
        await limits.settle(await ask(limits, first), used(100))
        await refused(limits, first)
        await ask(limits, new_team(tokens=100))

    with_limits(test)


def test_money_of_a_crashed_gateway_is_freed(monkeypatch):
    monkeypatch.setattr(limits_module, "HOLD_MS", 100)

    async def test(limits):
        team = new_team(tokens=100)
        await ask(limits, team)
        await refused(limits, team)
        await asyncio.sleep(0.2)
        await ask(limits, team)

    with_limits(test)


def test_third_question_with_rpm_two_is_refused(gateway):
    ais = FakeAIs()
    gateway.app.state.http = ais.http()
    headers = team_headers(limits={"rpm": 2})
    replies = [gateway.post(PATH, json=QUESTION, headers=headers) for _ in range(3)]
    assert [r.status_code for r in replies] == [200, 200, 429]
    assert replies[2].json()["error"]["code"] == "rate_limit_exceeded"
    assert "2 requests per minute" in replies[2].json()["error"]["message"]
    assert 1 <= int(replies[2].headers["retry-after"]) <= 60
    assert len(ais.requests) == 2


def test_failed_calls_give_the_budget_back_through_the_gateway(gateway):
    headers = team_headers(limits={"token_budget": 10})
    gateway.app.state.http = FakeAIs(
        **{name: lambda: httpx.Response(401) for name in ("big", "small", "gemini", "sarvam", "gnani")}
    ).http()
    assert gateway.post(PATH, json=QUESTION, headers=headers).status_code == 502
    gateway.app.state.http = FakeAIs(big=lambda: answer(usage=usage(5, 5))).http()
    gateway.app.state.breakers.clear()
    assert gateway.post(PATH, json=QUESTION, headers=headers).status_code == 200
    assert gateway.post(PATH, json=QUESTION, headers=headers).status_code == 429


def test_zero_budget_through_the_gateway(gateway):
    ais = FakeAIs()
    gateway.app.state.http = ais.http()
    headers = team_headers(limits={"budget_inr": Decimal(0)})
    r = gateway.post(PATH, json=QUESTION, headers=headers)
    assert r.status_code == 429 and "rupee budget" in r.json()["error"]["message"]
    assert ais.requests == []


def test_redis_down_is_a_503(gateway):
    ais = FakeAIs()
    gateway.app.state.http = ais.http()
    # Nothing listens on port 1.
    gateway.app.state.limits = Limits(
        redis.from_url("redis://127.0.0.1:1", socket_connect_timeout=0.2)
    )
    r = gateway.post(PATH, json=QUESTION, headers=team_headers())
    assert r.status_code == 503 and r.json()["error"]["code"] == "limits_unavailable"
    assert ais.requests == []
