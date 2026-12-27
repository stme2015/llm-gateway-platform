import time
from contextlib import contextmanager


class Timing:
    """Measures each part of the gateway's own work for one request."""

    def __init__(self):
        self.start = time.perf_counter()
        self.parts: dict[str, float] = {}

    @contextmanager
    def part(self, name: str):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.parts[name] = self.get(name) + time.perf_counter() - start

    def get(self, *names: str) -> float:
        return sum(self.parts.get(name, 0.0) for name in names)

    def finish(self, waited: float) -> tuple[float, dict[str, float]]:
        """Returns the overhead and its parts in ms, without the time spent waiting for AIs."""
        total = time.perf_counter() - self.start - waited
        parts = {**self.parts, "other": total - sum(self.parts.values())}
        return total * 1000, {name: seconds * 1000 for name, seconds in parts.items()}
