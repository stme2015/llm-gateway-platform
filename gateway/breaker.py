import time

MAX_FAILURES = 3
REST_SECONDS = 30


class Breaker:
    """Stops sending requests to a model that keeps failing.

    The state is in memory, so it is not shared between gateway processes.
    There is no await in here, so two requests can never run this code at the same moment.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.failures = 0
        self.rest_until = 0.0
        self.tester = None

    @property
    def is_open(self) -> bool:
        return self.failures >= MAX_FAILURES

    def allow(self, caller: object) -> bool:
        if not self.is_open:
            return True
        if self.tester is not None or self.clock() < self.rest_until:
            return False
        self.tester = caller
        return True

    def success(self) -> None:
        self.failures = 0
        self.tester = None

    def failure(self) -> None:
        self.failures += 1
        self.tester = None
        if self.is_open:
            self.rest_until = self.clock() + REST_SECONDS

    def release(self, caller: object) -> None:
        """Ends a test that proved nothing, for example when the customer left."""
        if self.tester is caller:
            self.tester = None
