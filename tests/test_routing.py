import pytest

from gateway.routing import Times, make_order
from tests.fakes import (
    ALL, BIG, GEMINI, GNANI, QUESTION, SARVAM, SMALL, FakeAIs, team_headers,
)

BEST = [BIG, GEMINI, SMALL, SARVAM, GNANI]
CHEAPEST = [SMALL, SARVAM, BIG, GEMINI, GNANI]


@pytest.mark.parametrize("wanted", ["auto", None, "no-such-model"])
@pytest.mark.parametrize("policy, order", [("best_quality", BEST), ("cheapest", CHEAPEST)])
def test_unknown_model_uses_the_team_policy(wanted, policy, order):
    assert make_order(ALL, wanted, policy, Times(), False) == order


def test_known_model_goes_first_and_the_policy_is_the_backup():
    order = make_order(ALL, SARVAM.model, "best_quality", Times(), False)
    assert order == [SARVAM, BIG, GEMINI, SMALL, GNANI]


def test_policy_name_as_model():
    assert make_order(ALL, "cheapest", "best_quality", Times(), False) == CHEAPEST


def test_fastest_uses_measured_times_and_tries_unmeasured_first():
    times = Times()
    for provider, seconds in [(BIG, 3), (SMALL, 1), (GEMINI, 2), (SARVAM, 4)]:
        times.add(provider.model, False, seconds)
    assert make_order(ALL, "auto", "fastest", times, False) == [GNANI, SMALL, GEMINI, BIG, SARVAM]
    # Nothing was measured for streams, so normal times must not change that order.
    assert make_order(ALL, "auto", "fastest", times, True) == ALL


def test_team_policy_is_read_from_the_database(gateway):
    gateway.app.state.http = FakeAIs().http()
    r = gateway.post(
        "/v1/chat/completions", json=QUESTION, headers=team_headers("cheapest")
    )
    assert r.headers["x-tomato-model"] == SMALL.model
