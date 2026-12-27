import json
import logging
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager

import asyncpg
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from gateway import eval_hooks, topics
from gateway.breaker import Breaker
from gateway.calls import Answer, Call, sse
from gateway.errors import GatewayError, error
from gateway.limits import Hold, Limits, finish_even_if_cancelled
from gateway.privacy import hide_request
from gateway.providers import Provider, provider_names, ready_providers
from gateway.routing import Times, make_order
from gateway.schema import Schema, as_pieces, read_schema
from gateway.teams import Teams
from gateway.timing import Timing
from gateway.usage import Usage, tokens_in
from shared.db import database_url
from shared.redis_client import connect_redis

log = logging.getLogger("gateway")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not log.handlers:
        log.addHandler(logging.StreamHandler())
        log.setLevel(logging.INFO)
    # Connections are opened once and shared by all requests.
    app.state.db = await asyncpg.create_pool(database_url(), min_size=1)
    app.state.redis = connect_redis()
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
    request.state.hidden = 0
    try:
        response, waited = await handle_chat(request, trace_id, timing)
    except GatewayError as e:
        response = error(e.status, e.message, e.code, e.headers)
        waited = e.waited

    overhead_ms, parts = timing.finish(waited)
    response.headers["X-Tomato-Trace-Id"] = trace_id
    response.headers["X-Tomato-Hidden"] = str(request.state.hidden)
    response.headers["X-Tomato-Overhead-Ms"] = f"{overhead_ms:.1f}"
    response.headers["Server-Timing"] = ", ".join(f"{n};dur={ms:.2f}" for n, ms in parts.items())
    log.info(
        "trace=%s status=%s hidden=%s overhead=%.1f ms (%s)",
        trace_id,
        response.status_code,
        request.state.hidden,
        overhead_ms,
        " ".join(f"{n}={ms:.1f}" for n, ms in parts.items()),
    )
    return response


async def ask_with_schema(
    call: Call, schema: Schema, order: list[Provider], chaos: str | None
) -> Answer:
    answer = await call.run(order, chaos)
    wrong = schema.find_errors(answer.reply)
    if wrong:
        log.info("trace=%s model=%s repairing JSON", call.trace_id, answer.provider.model)
        call.request = schema.ask_repair(call.request, *wrong)
        # sorted() moves the same AI to the front and keeps the others as backups.
        order = sorted(order, key=lambda p: p != answer.provider)
        answer = await call.run(order, chaos)
        if schema.find_errors(answer.reply):
            raise GatewayError(
                502, "The AI's answer did not fit the JSON schema, even after a repair.",
                "schema_failed",
            )
    return answer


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

    with timing.part("hiding"):
        try:
            body, request.state.hidden = hide_request(body)
        except RecursionError:
            raise GatewayError(400, "The request is nested too deeply.", "invalid_json") from None

    with timing.part("checking"):
        blocked = team["blocked_topics"]
        question = topics.newest_question(body["messages"]) if blocked else ""
        if topics.has_blocked_word(blocked, question):
            raise topics.refusal()
        schema = read_schema(body)
        wants_stream = bool(body.get("stream"))
        options = body.get("stream_options")
        wants_usage = isinstance(options, dict) and bool(options.get("include_usage"))
        if schema:
            body = schema.add_to(body)

    chaos = chaos_provider(request)
    with timing.part("choosing"):
        providers = ready_providers()
        if not providers:
            raise GatewayError(
                503, "No AI provider is set up. Check the .env file.", "no_provider"
            )
        order = make_order(
            providers, body.get("model"), team["policy"], state.times, bool(body.get("stream"))
        )
        check, checkers = None, []
        if question:
            cheapest = make_order(providers, None, "cheapest", state.times, False)
            checkers = topics.choose(cheapest, chaos, state.breakers)
            check = topics.make_check(blocked, question)
            check_guess = topics.guess(check, cheapest[0].model)

    with timing.part("limits"):
        hold = await state.limits.reserve(
            team, body, len(raw), order[0].model, check_guess if checkers else None
        )

    usages: list[Usage] = []

    def new_check(check_request: dict) -> Call:
        # Short yes or no answers must not change the times that "fastest" uses.
        return Call(
            state.http, state.breakers, Times(), check_request, trace_id, timing,
            check_guess.input_tokens, usages,
        )

    call = Call(
        state.http, state.breakers, state.times, body, trace_id, timing, tokens_in(len(raw)), usages
    )
    answer = None
    waited = 0.0
    try:
        if check:
            is_blocked, waited = await topics.is_blocked(check, checkers, new_check, trace_id)
            if is_blocked:
                raise topics.refusal()
        if schema:
            answer = await ask_with_schema(call, schema, order, chaos)
        else:
            answer = await call.run(order, chaos)
    except GatewayError as e:
        e.waited = waited + call.waited
        raise
    finally:
        # A stream is not over yet, so StreamReply corrects its budget at the end.
        if answer is None or not call.stream:
            with timing.part("limits"):
                await finish_even_if_cancelled(state.limits.settle(hold, call.usages))

    if call.stream:
        response = StreamReply(call, answer, state.limits, hold)
    elif wants_stream:
        pieces = [sse(piece) for piece in as_pieces(answer.reply, wants_usage)]
        response = Response(
            "".join(pieces) + "data: [DONE]\n\n",
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )
    else:
        response = JSONResponse(answer.reply)
    response.headers["X-Tomato-Provider"] = answer.provider.name
    response.headers["X-Tomato-Model"] = answer.provider.model
    response.headers["X-Tomato-Fallback"] = "false" if answer.provider == order[0] else "true"
    return response, waited + call.waited
