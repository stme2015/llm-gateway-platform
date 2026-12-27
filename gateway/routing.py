from gateway.prices import cheapest_first
from gateway.providers import Provider
from shared.settings import settings

BEST_QUALITY = [
    settings.groq_model,
    settings.gemini_model,
    settings.groq_small_model,
    settings.sarvam_model,
    settings.gnani_model,
]
POLICIES = ("best_quality", "cheapest", "fastest")


class Times:
    """Average answer time of each model, measured from real requests."""

    def __init__(self):
        self.average = {}

    def add(self, model: str, stream: bool, seconds: float) -> None:
        # A stream is timed to its first piece and a normal reply to its end,
        # so the two are never mixed.
        old = self.average.get((model, stream), seconds)
        self.average[(model, stream)] = 0.8 * old + 0.2 * seconds

    def get(self, model: str, stream: bool) -> float:
        # A model with no measurement gets 0, so it is tried first and gets measured.
        return self.average.get((model, stream), 0.0)


def choose_policy(wanted: str | None, team_policy: str) -> str:
    return wanted if wanted in POLICIES else team_policy


def make_order(
    providers: list[Provider], wanted: str | None, team_policy: str, times: Times, stream: bool
) -> list[Provider]:
    policy = choose_policy(wanted, team_policy)
    if policy == "fastest":
        ranked = sorted(providers, key=lambda p: times.get(p.model, stream))
    elif policy == "cheapest":
        ranked = sorted(providers, key=lambda p: cheapest_first(p.model))
    else:
        order = BEST_QUALITY
        ranked = sorted(
            providers, key=lambda p: order.index(p.model) if p.model in order else len(order)
        )
    # sorted() keeps the order of equal items, so this only moves the wanted model to the front.
    return sorted(ranked, key=lambda p: p.model != wanted)
