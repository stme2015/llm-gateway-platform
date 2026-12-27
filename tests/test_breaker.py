import asyncio
from collections import defaultdict

import httpx
import pytest

from gateway.breaker import MAX_FAILURES, REST_SECONDS, Breaker
from gateway.calls import GatewayError
from tests.fakes import BIG, GEMINI, SARVAM, FakeAIs, answer, new_call


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def breakers(clock):
    return defaultdict(lambda: Breaker(clock))


def rest(breaker):
    for _ in range(MAX_FAILURES):
        breaker.failure()


def test_opens_after_three_failures_in_a_row(clock):
    b = Breaker(clock)
    b.failure(), b.failure(), b.success(), b.failure(), b.failure()
    assert b.allow("a")
    b.failure()
    assert not b.allow("a")


def test_resting_ai_is_skipped(breakers):
    rest(breakers[BIG.model])
    ais = FakeAIs()
    result = asyncio.run(new_call(ais, breakers=breakers).run([BIG, GEMINI]))
    assert result.provider == GEMINI and ais.models == [GEMINI.model]


@pytest.mark.parametrize("works", [True, False])
def test_only_one_test_request_after_the_rest(breakers, clock, works):
    rest(breakers[BIG.model])
    clock.now += REST_SECONDS

    async def slow():
        await asyncio.sleep(0.1)
        return answer() if works else httpx.Response(500)

    ais = FakeAIs(big=slow)

    async def twenty_at_once():
        calls = [new_call(ais, breakers=breakers) for _ in range(20)]
        return await asyncio.gather(*(c.run([BIG, GEMINI]) for c in calls))

    results = asyncio.run(twenty_at_once())
    assert ais.models.count(BIG.model) == 1
    assert len(results) == 20
    assert breakers[BIG.model].is_open is not works


def test_cancelled_test_request_lets_the_next_one_through(breakers, clock):
    rest(breakers[BIG.model])
    clock.now += REST_SECONDS
    ais = FakeAIs(big=lambda: asyncio.sleep(5))

    async def cancel_it():
        task = asyncio.create_task(new_call(ais, breakers=breakers).run([BIG]))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_it())
    assert ais.models == [BIG.model]
    assert breakers[BIG.model].allow("next")


def test_another_request_cannot_end_the_test(clock):
    b = Breaker(clock)
    rest(b)
    clock.now += REST_SECONDS
    assert b.allow("tester")
    b.release("someone else")
    assert not b.allow("third")


def rest_all(breakers, clock):
    # Gemini rests first, so its rest also ends first.
    for provider in (GEMINI, BIG, SARVAM):
        rest(breakers[provider.model])
        clock.now += 1


def test_all_resting_tries_the_one_that_is_ready_soonest(breakers, clock):
    rest_all(breakers, clock)
    ais = FakeAIs()
    result = asyncio.run(new_call(ais, breakers=breakers).run([BIG, SARVAM, GEMINI]))
    assert result.provider == GEMINI and ais.models == [GEMINI.model]
    assert not breakers[GEMINI.model].is_open


def test_last_try_never_uses_the_chaos_provider(breakers, clock):
    rest_all(breakers, clock)
    ais = FakeAIs()
    call = new_call(ais, breakers=breakers)
    result = asyncio.run(call.run([BIG, SARVAM, GEMINI], chaos="gemini"))
    assert result.provider == BIG and ais.models == [BIG.model]


def test_last_try_is_a_single_try(breakers, clock):
    rest_all(breakers, clock)
    ais = FakeAIs(gemini=httpx.Response(500))
    with pytest.raises(GatewayError) as e:
        asyncio.run(new_call(ais, breakers=breakers).run([BIG, SARVAM, GEMINI]))
    assert e.value.status == 502 and ais.models == [GEMINI.model]
