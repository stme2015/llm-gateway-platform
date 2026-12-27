import json
import logging
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager

import asyncpg
import httpx
import redis.asyncio as redis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from gateway import eval_hooks
from gateway.breaker import Breaker
from gateway.calls import Answer, Call
from gateway.errors import GatewayError, error
from gateway.limits import Hold, Limits, finish_even_if_cancelled
from gateway.providers import provider_names, ready_providers
from gateway.routing import Times, make_order
from gateway.teams import Teams
from gateway.timing import Timing
from gateway.usage import tokens_in
from shared.settings import settings

log = logging.getLogger("gateway")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not log.handlers:
        log.addHandler(logging.StreamHandler())
        log.setLevel(logging.INFO)
    # Connections are opened once and shared by all requests.
    app.state.db = await asyncpg.create_pool(settings.database_url)
    app.state.redis = redis.from_url(
        settings.redis_url, socket_connect_timeout=1, socket_timeout=1
    )
    # No timeout here: gateway/calls.py sets a limit on every wait.
    app.state.http = httpx.AsyncClient(timeout=None)
    app.state.teams = Teams(app.state.db)
    app.state.limits = Limits(app.state.redis)
    app.state.breakers = defaultdict(Breaker)
    app.state.times = Times()
    yield
    await app.state.http.aclose()
    await app.state.redis.aclose()
    await app.state.db.close()


app = FastAPI(title="Tomato gateway", lifespan=lifespan)
app.include_router(eval_hooks.router)


def find_problem(body) -> tuple[str, str] | None:
    if not isinstance(body, dict) or not body.get("messages"):
        return "'messages' is required.", "missing_messages"
    messages = body["messages"]
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        return "'messages' must be a list of objects.", "invalid_messages"
    for message in messages:
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
            return "'tool_calls' must be a list of objects.", "invalid_messages"
    if not isinstance(body.get("model", ""), str):
        return "'model' must be text.", "invalid_model"
    return None


def refuse_constant(name: str):
    # Python reads NaN and Infinity, but they are not JSON and cannot be sent on.
    raise ValueError(name)


def chaos_provider(request: Request) -> str | None:
    name, _, value = request.headers.get("x-tomato-chaos", "").partition("=")
    return value.strip().lower() if name.strip().lower() == "fail-provider" else None


class StreamReply(StreamingResponse):
    """Closes the provider connection and corrects the budget, even if the customer leaves."""

    def __init__(self, call: Call, answer: Answer, limits: Limits, hold: Hold):
        super().__init__(
            call.relay(answer),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )
        self.call, self.answer, self.limits, self.hold = call, answer, limits, hold

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await finish_even_if_cancelled(self._end())

    async def _end(self):
        try:
            await self.call.close(self.answer)
        finally:
            await self.limits.settle(self.hold, self.call.usages)


@app.get("/health")
async def health():
    return {"status": "ok", "providers": provider_names()}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    timing = Timing()
    trace_id = uuid.uuid4().hex
    waited = 0.0
    try:
        response, waited = await handle_chat(request, trace_id, timing)
    except GatewayError as e:
        response = error(e.status, e.message, e.code, e.headers)
        waited = e.waited

    overhead_ms, parts = timing.finish(waited)
    response.headers["X-Tomato-Trace-Id"] = trace_id
    response.headers["X-Tomato-Overhead-Ms"] = f"{overhead_ms:.1f}"
    response.headers["Server-Timing"] = ", ".join(f"{n};dur={ms:.2f}" for n, ms in parts.items())
    log.info(
        "trace=%s status=%s overhead=%.1f ms (%s)",
        trace_id,
        response.status_code,
        overhead_ms,
        " ".join(f"{n}={ms:.1f}" for n, ms in parts.items()),
    )
    return response


async def handle_chat(request: Request, trace_id: str, timing: Timing) -> tuple[Response, float]:
    """Returns the response and the seconds spent waiting for providers."""
    state = request.app.state
    with timing.part("key"):
        team = await state.teams.find(request.headers.get("authorization", ""))
    if team is None:
        raise GatewayError(401, "Missing or wrong API key.", "invalid_api_key")

    with timing.part("reading"):
        raw = await request.body()
        try:
            body = json.loads(raw, parse_constant=refuse_constant)
        except ValueError:
            raise GatewayError(400, "The request body is not valid JSON.", "invalid_json") from None
        problem = find_problem(body)
    if problem:
        raise GatewayError(400, *problem)

    with timing.part("choosing"):
        providers = ready_providers()
        if not providers:
            raise GatewayError(
                503, "No AI provider is set up. Check the .env file.", "no_provider"
            )
        order = make_order(
            providers, body.get("model"), team["policy"], state.times, bool(body.get("stream"))
        )

    with timing.part("limits"):
        hold = await state.limits.reserve(team, body, len(raw), order[0].model)

    call = Call(
        state.http, state.breakers, state.times, body, trace_id, timing, tokens_in(len(raw))
    )
    answer = None
    try:
        answer = await call.run(order, chaos_provider(request))
    except GatewayError as e:
        e.waited = call.waited
        raise
    finally:
        # A stream is not over yet, so StreamReply corrects its budget at the end.
        if answer is None or not call.stream:
            with timing.part("limits"):
                await finish_even_if_cancelled(state.limits.settle(hold, call.usages))

    if call.stream:
        response = StreamReply(call, answer, state.limits, hold)
    else:
        response = JSONResponse(answer.reply)
    response.headers["X-Tomato-Provider"] = answer.provider.name
    response.headers["X-Tomato-Model"] = answer.provider.model
    response.headers["X-Tomato-Fallback"] = "false" if answer.provider == order[0] else "true"
    return response, call.waited
