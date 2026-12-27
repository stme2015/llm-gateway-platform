"""The password for changes. Looking at things and asking questions never needs it."""

import hashlib
import hmac
import time
from collections import deque

from fastapi import Request

from gateway.errors import GatewayError
from shared.settings import settings

MAX_WRONG = 10
SECONDS = 60


class PasswordGuard:
    """Counts wrong tries of all visitors together, because an address can be faked."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.wrong = deque()

    def check(self, given: str | None) -> None:
        if not settings.admin_password:
            raise GatewayError(
                403, "Changes are turned off: no ADMIN_PASSWORD is set.", "changes_off"
            )
        if given is None:
            raise GatewayError(401, "This change needs the admin password.", "password_needed")
        now = self.clock()
        while self.wrong and self.wrong[0] <= now - SECONDS:
            self.wrong.popleft()
        if len(self.wrong) >= MAX_WRONG:
            wait = max(1, round(self.wrong[0] + SECONDS - now))
            raise GatewayError(
                429, f"Too many wrong passwords. Try again in {wait} s.", "too_many_tries",
                {"Retry-After": str(wait)},
            )
        # Hashes have the same length, and compare_digest takes the same time for any
        # difference, so the answer time says nothing about the password.
        hashes = [
            hashlib.sha256(text).digest()
            for text in (given.encode("latin-1", "replace"), settings.admin_password.encode())
        ]
        if not hmac.compare_digest(*hashes):
            self.wrong.append(now)
            raise GatewayError(401, "Wrong admin password.", "wrong_password")


async def need_password(request: Request) -> None:
    request.app.state.password_guard.check(request.headers.get("x-admin-password"))


async def read_body(request: Request) -> dict:
    try:
        body = await request.json() if await request.body() else {}
    except ValueError:
        raise GatewayError(400, "The body is not valid JSON.", "invalid_json") from None
    if not isinstance(body, dict):
        raise GatewayError(400, "The body must be a JSON object.", "invalid_body")
    return body
