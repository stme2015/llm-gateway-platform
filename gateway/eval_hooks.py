import math
import uuid
from decimal import Decimal

from fastapi import APIRouter, Request

from gateway.errors import GatewayError, error
from gateway.providers import provider_names
from shared.settings import settings
from shared.teams import add_team

router = APIRouter(prefix="/api/eval")

DEFAULT_RPM = 120
# These addresses have no password, so a team made here never gets an unlimited budget.
DEFAULT_BUDGET_INR = 50
MAX_RPM = 1_000_000
MAX_BUDGET_INR = 10_000_000


def check_enabled() -> None:
    if not settings.eval_hooks:
        raise GatewayError(404, "Not found.", "not_found")


def read_options(body) -> dict:
    if not isinstance(body, dict):
        raise GatewayError(400, "The body must be a JSON object.", "invalid_body")
    # A null value is the same as a value that was not sent.
    sent = {name: value for name, value in body.items() if value is not None}
    rpm = sent.get("rpm", DEFAULT_RPM)
    budget = sent.get("budget_inr", DEFAULT_BUDGET_INR)
    topics = sent.get("blocked_topics", [])

    # type() is used because isinstance(True, int) is True in Python.
    if type(rpm) is not int or not 1 <= rpm <= MAX_RPM:
        raise GatewayError(400, "'rpm' must be a whole number of at least 1.", "invalid_rpm")
    if (
        type(budget) not in (int, float)
        or not math.isfinite(budget)
        or not 0 <= budget <= MAX_BUDGET_INR
    ):
        raise GatewayError(400, "'budget_inr' must be a number, 0 or more.", "invalid_budget")
    if not isinstance(topics, list) or not all(isinstance(t, str) for t in topics):
        raise GatewayError(400, "'blocked_topics' must be a list of texts.", "invalid_topics")
    return {
        "rpm": rpm,
        "budget_inr": Decimal(str(budget)),
        "blocked_topics": topics,
        # A budget test may repeat one question. Answers from memory cost nothing, so the
        # budget would never run out.
        "cache_on": "budget_inr" not in sent,
    }


@router.post("/team")
async def create_eval_team(request: Request):
    try:
        check_enabled()
        try:
            body = await request.json() if await request.body() else {}
        except ValueError:
            raise GatewayError(400, "The body is not valid JSON.", "invalid_json") from None
        options = read_options(body)
    except GatewayError as e:
        return error(e.status, e.message, e.code)
    async with request.app.state.db.acquire() as db:
        return {"api_key": await add_team(db, f"eval-{uuid.uuid4()}", **options)}


@router.get("/providers")
async def list_providers():
    try:
        check_enabled()
    except GatewayError as e:
        return error(e.status, e.message, e.code)
    return {"providers": provider_names()}
