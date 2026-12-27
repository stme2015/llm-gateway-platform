import json
import logging
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager

import asyncpg
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from gateway import eval_hooks, topics
from control_plane import evals as eval_paths
from control_plane import pages
from control_plane import prompts as prompt_paths
from control_plane import teams as team_paths
from control_plane import traces as trace_paths
from control_plane.admin import PasswordGuard
from gateway.breaker import Breaker
from gateway.cache import Cache, Lookup, group_key, guesses, hit_reply, plain_question
from gateway.calls import Answer, Call, sse
from gateway.demo import start_demo_team
from gateway.errors import GatewayError, error
from gateway.limits import Hold, Limits, finish_even_if_cancelled
from gateway.prices import cost
from gateway.privacy import hide_request
from gateway.prompts import Prompts, add_prompt
from gateway.providers import Provider, provider_names, ready_providers
from gateway.routing import Times, choose_policy, make_order
from gateway.schema import Schema, as_pieces, read_schema
from gateway.teams import Teams
from gateway.timing import Timing
from gateway.traces import KEEP_LETTERS, Trace, Traces, clean
from gateway.usage import tokens_in
from refund_agent import api as refund_api
from shared.db import database_url
from shared.redis_client import connect_redis
from shared.settings import settings

log = logging.getLogger("gateway")

# One agent step can take the gateway's full time limit.
AGENT_SECONDS = settings.total_seconds + 20
CACHE_WORDS = {True: "hit", False: "miss", None: "skipped"}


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
    app.state.agent_http = httpx.AsyncClient(base_url=settings.gateway_url, timeout=AGENT_SECONDS)
    app.state.demo_key = await start_demo_team(app.state.db)
    app.state.password_guard = PasswordGuard()
    app.state.prompts = Prompts(app.state.db)
    app.state.teams = Teams(app.state.db)
    app.state.limits = Limits(app.state.redis)
    app.state.cache = Cache(app.state.db)
    # Its own connection, so that slow traces never hold up the limits.
    trace_redis = connect_redis()
    app.state.traces = Traces(trace_redis)
    app.state.breakers = defaultdict(Breaker)
    app.state.times = Times()
    yield
    await app.state.cache.stop()
    await app.state.traces.stop()
    await trace_redis.aclose()
    await app.state.agent_http.aclose()
    await app.state.http.aclose()
    await app.state.redis.aclose()
    await app.state.db.close()


app = FastAPI(title="Tomato gateway", lifespan=lifespan)
app.include_router(eval_hooks.router)
app.include_router(trace_paths.router)
app.include_router(refund_api.router)
app.include_router(prompt_paths.router)
app.include_router(eval_paths.router)
app.include_router(team_paths.router)
app.include_router(pages.router)
app.mount("/static", StaticFiles(directory=pages.WEB))


@app.exception_handler(GatewayError)
async def show_error(request: Request, e: GatewayError) -> Response:
    return error(e.status, e.message, e.code, e.headers)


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
    if not isinstance(body.get("fallback", True), bool):
        return "'fallback' must be true or false.", "invalid_fallback"
    return None


def refuse_constant(name: str):
    # Python reads NaN and Infinity, but they are not JSON and cannot be sent on.
    raise ValueError(name)


def chaos_provider(request: Request) -> str | None:
    name, _, value = request.headers.get("x-tomato-chaos", "").partition("=")
    return value.strip().lower() if name.strip().lower() == "fail-provider" else None


class StreamReply(StreamingResponse):
    """Cleans up after a stream, even if the customer leaves: connection, budget and trace."""

    def __init__(
        self, call: Call, answer: Answer, limits: Limits, hold: Hold, trace: Trace,
        traces: Traces, cache: Cache | None = None, lookup: Lookup | None = None,
    ):
        super().__init__(
            call.relay(answer),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )
        self.call, self.answer, self.limits, self.hold = call, answer, limits, hold
        self.trace, self.traces = trace, traces
        self.cache, self.lookup = cache, lookup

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
            self.trace.error = self.call.stream_error
            self.trace.answer = self.call.text
            self.traces.add(self.trace)
            if self.lookup and self.call.stream_error is None:
                self.cache.save_later(self.lookup, self.answer.provider)


@app.get("/health")
async def health():
    return {"status": "ok", "providers": provider_names()}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    return await answer_chat(request, request.headers.get("authorization", ""))


@app.post("/api/demo/chat/completions")
async def demo_chat_completions(request: Request) -> Response:
    """The same for screens. Without a key of their own, visitors ask as the demo team."""
    own_key = request.headers.get("authorization")
    return await answer_chat(request, own_key or f"Bearer {request.app.state.demo_key}")


async def answer_chat(request: Request, authorization: str) -> Response:
    timing = Timing()
    trace = Trace(uuid.uuid4().hex)
    traces = request.app.state.traces
    waited = 0.0
    try:
        response, waited = await handle_chat(request, authorization, trace, timing)
    except GatewayError as e:
        response = error(e.status, e.message, e.code, e.headers)
        waited = e.waited
        trace.error = e.code
    except Exception:
        trace.status, trace.error = 500, "internal_error"
        traces.add(trace)
        raise

    overhead_ms, parts = timing.finish(waited)
    response.headers["X-Tomato-Trace-Id"] = trace.id
    response.headers["X-Tomato-Hidden"] = str(trace.hidden)
    response.headers["X-Tomato-Cache"] = CACHE_WORDS[trace.cache_hit]
    if trace.prompt:
        response.headers["X-Tomato-Prompt"] = f"{trace.prompt}@{trace.prompt_version}"
    # The cost of a stream is known only when it ends, and headers are sent first.
    if not isinstance(response, StreamReply):
        micro = sum(cost(u.model, *u.tokens) for u in trace.usages)
        response.headers["X-Tomato-Cost-Inr"] = f"{micro / 1_000_000:.6f}"
    response.headers["X-Tomato-Overhead-Ms"] = f"{overhead_ms:.1f}"
    response.headers["Server-Timing"] = ", ".join(f"{n};dur={ms:.2f}" for n, ms in parts.items())
    log.info(
        "trace=%s status=%s hidden=%s overhead=%.1f ms (%s)",
        trace.id,
        response.status_code,
        trace.hidden,
        overhead_ms,
        " ".join(f"{n}={ms:.1f}" for n, ms in parts.items()),
    )
    trace.status, trace.overhead_ms, trace.overhead_parts = response.status_code, overhead_ms, parts
    # A stream is not over yet, so StreamReply saves its trace at the end.
    if not isinstance(response, StreamReply):
        traces.add(trace)
    return response


async def ask_with_schema(
    call: Call, schema: Schema, order: list[Provider], chaos: str | None
) -> Answer:
    answer = await call.run(order, chaos)
    wrong = schema.find_errors(answer.reply)
    if wrong:
        call.tries[-1]["error"] = "the answer did not fit the JSON schema"
        call.purpose = "repair"
        log.info("trace=%s model=%s repairing JSON", call.trace_id, answer.provider.model)
        call.request = schema.ask_repair(call.request, *wrong)
        # sorted() moves the same AI to the front and keeps the others as backups.
        order = sorted(order, key=lambda p: p != answer.provider)
        answer = await call.run(order, chaos)
        if schema.find_errors(answer.reply):
            call.tries[-1]["error"] = "the repair did not fit the JSON schema"
            raise GatewayError(
                502, "The AI's answer did not fit the JSON schema, even after a repair.",
                "schema_failed",
            )
    return answer


def reply_at_once(reply: dict, stream: bool, wants_usage: bool) -> Response:
    """Sends a finished answer, as one reply or in the form of a stream."""
    if not stream:
        return JSONResponse(reply)
    pieces = [sse(piece) for piece in as_pieces(reply, wants_usage)]
    return Response(
        "".join(pieces) + "data: [DONE]\n\n",
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


async def handle_chat(
    request: Request, authorization: str, trace: Trace, timing: Timing
) -> tuple[Response, float]:
    """Returns the response and the seconds spent waiting for providers."""
    state = request.app.state
    with timing.part("key"):
        team = await state.teams.find(authorization)
    if team is None:
        raise GatewayError(401, "Missing or wrong API key.", "invalid_api_key")
    trace.team_id, trace.team = team["id"], team["name"]
    trace.set_session(request.headers.get("x-tomato-session"))

    with timing.part("reading"):
        raw = await request.body()
        try:
            body = json.loads(raw, parse_constant=refuse_constant)
        except ValueError:
            raise GatewayError(400, "The request body is not valid JSON.", "invalid_json") from None
        problem = find_problem(body)
    if problem:
        raise GatewayError(400, *problem)

    may_switch = body.pop("fallback", True)
    size = len(raw)
    if body.get("prompt") is not None:
        with timing.part("prompt"):
            body, prompt = await add_prompt(state.prompts, body)
            trace.prompt, trace.prompt_version = prompt["name"], prompt["version"]
            size += len(prompt["text"].encode())
    else:
        body.pop("prompt", None)

    with timing.part("hiding"):
        try:
            body, trace.hidden = hide_request(body)
        except RecursionError:
            raise GatewayError(400, "The request is nested too deeply.", "invalid_json") from None

    with timing.part("checking"):
        newest = topics.newest_question(body["messages"])
        # After a tool call, the newest message is the tool's result.
        shown = newest or str(body["messages"][-1].get("content") or "")
        trace.question = clean(shown)[:KEEP_LETTERS]
        trace.policy = choose_policy(body.get("model"), team["policy"])
        trace.stream = bool(body.get("stream"))
        blocked = team["blocked_topics"]
        question = newest if blocked else ""
        if topics.has_blocked_word(blocked, question):
            raise topics.refusal()
        schema = read_schema(body)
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
        # An eval turns switching off, and a chaos request tests the backup: both need an AI.
        real = may_switch and "x-tomato-chaos" not in request.headers
        may_use_cache = settings.cache and team["cache_on"] and real
        plain = None
        if may_use_cache and not trace.hidden and not schema:
            plain = plain_question(body)
        order = make_order(
            providers, body.get("model"), team["policy"], state.times, bool(body.get("stream"))
        )
        if not may_switch:
            order = order[:1]
        check, checkers = None, []
        if question:
            cheapest = make_order(providers, None, "cheapest", state.times, False)
            checkers = topics.choose(cheapest, chaos, state.breakers)
            check = topics.make_check(blocked, question)
            check_guess = topics.guess(check, cheapest[0].model)
        guessed = [check_guess] if checkers else []
        if plain:
            guessed += guesses(plain)

    with timing.part("limits"):
        hold = await state.limits.reserve(team, body, size, order[0].model, guessed)

    def new_check(check_request: dict, purpose: str = "topic check") -> Call:
        # Short yes or no answers must not change the times that "fastest" uses.
        return Call(
            state.http, state.breakers, Times(), check_request, trace.id, timing,
            tokens_in(len(json.dumps(check_request, ensure_ascii=False).encode())),
            trace.usages, trace.tries, purpose,
        )

    call = Call(
        state.http, state.breakers, state.times, body, trace.id, timing,
        tokens_in(size), trace.usages, trace.tries,
    )
    lookup = None
    if plain:
        models = [p.model for p in providers]
        prompt_used = [trace.prompt, trace.prompt_version]
        lookup = Lookup(
            state.db, state.http, state.breakers, team,
            group_key(body, trace.policy, models, prompt_used, blocked),
            plain, providers, timing, trace.usages, trace.tries, new_check,
        )
        call.whole = lookup.whole
    answer = hit = None
    waited = 0.0
    try:
        if lookup:
            hit = await lookup.same_words()
        if check and not hit:
            is_blocked, waited = await topics.is_blocked(check, checkers, new_check, trace.id)
            if is_blocked:
                raise topics.refusal()
            if lookup and is_blocked is None:
                lookup.may_save = False
        if lookup:
            hit = hit or await lookup.similar()
            waited += lookup.waited
            trace.cache_hit = hit is not None
        if hit:
            pass
        elif schema:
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

    if hit:
        # No AI answered this request, so the trace names none. The headers name the first writer.
        reply = hit_reply(hit, trace.usages)
        trace.answer.add(reply)
        response = reply_at_once(reply, trace.stream, wants_usage)
        response.headers["X-Tomato-Provider"] = hit["provider"]
        response.headers["X-Tomato-Model"] = hit["model"]
        response.headers["X-Tomato-Fallback"] = "false"
        return response, waited

    trace.provider, trace.model = answer.provider.name, answer.provider.model
    trace.fallback = answer.provider != order[0]
    if not call.stream:
        trace.answer.add(answer.reply)
        if lookup:
            lookup.whole.add(answer.reply)
            state.cache.save_later(lookup, answer.provider)
    if call.stream:
        response = StreamReply(
            call, answer, state.limits, hold, trace, state.traces, state.cache, lookup
        )
    else:
        response = reply_at_once(answer.reply, trace.stream, wants_usage)
    response.headers["X-Tomato-Provider"] = answer.provider.name
    response.headers["X-Tomato-Model"] = answer.provider.model
    response.headers["X-Tomato-Fallback"] = "true" if trace.fallback else "false"
    return response, waited + call.waited
