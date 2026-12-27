import asyncio
import json
import logging
import random
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

from gateway.breaker import Breaker
from gateway.clean import has_answer, is_blank, is_finished, remove_reasoning
from gateway.errors import GatewayError
from gateway.providers import Provider
from gateway.routing import Times
from gateway.timing import Timing
from gateway.traces import AnswerText
from gateway.usage import Usage
from shared.settings import settings

log = logging.getLogger("gateway")

MAX_RETRY_AFTER = 2
# These 400 errors are about the provider, not about a bad request from the caller.
SWITCH_ON_400 = {("gnani", "content_filter"), ("groq", "tool_use_failed")}


class Failed(Exception):
    """One try failed, and another provider may still answer."""

    def __init__(self, reason, retry=False, counts=True, wait=0.0, timed_out=False):
        super().__init__(reason)
        self.reason = reason
        self.retry = retry
        self.counts = counts  # whether the circuit breaker counts it
        self.wait = wait
        self.timed_out = timed_out


@dataclass
class Answer:
    provider: Provider
    reply: dict | None = None
    # The next three are only for streams.
    response: httpx.Response | None = None
    pieces: AsyncIterator[dict] | None = None
    held: list[dict] | None = None


class Call:
    """Finds an answer for one customer request."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        breakers: dict[str, Breaker],
        times: Times,
        request: dict,
        trace_id: str = "",
        timing: Timing | None = None,
        input_guess: int = 0,
        usages: list[Usage] | None = None,
        tries: list[dict] | None = None,
        purpose: str = "answer",
    ):
        self.http = http
        self.breakers = breakers
        self.times = times
        self.request = request
        self.trace_id = trace_id
        self.timing = timing or Timing()
        self.input_guess = input_guess
        # One for each try. Several calls for one customer request can share the list.
        self.usages: list[Usage] = [] if usages is None else usages
        self.tries: list[dict] = [] if tries is None else tries
        self.purpose = purpose
        self.text = AnswerText()
        self.whole = None  # also collects the pieces, if the answer may be saved
        self.stream = bool(request.get("stream"))
        self.stream_error: str | None = "customer_left"  # until the stream has ended
        options = request.get("stream_options")
        self.wants_usage = isinstance(options, dict) and bool(options.get("include_usage"))
        self.deadline = time.perf_counter() + settings.total_seconds
        self.waited = 0.0  # time spent waiting for providers, not our own work
        self.last_failure: Failed | None = None

    async def run(
        self, order: list[Provider], chaos: str | None = None, may_retry: bool = True
    ) -> Answer:
        for provider in order:
            if provider.name == chaos:
                self._skip(provider, "chaos header")
        allowed = [p for p in order if p.name != chaos and self._can_do_tools(p)]
        if not allowed:
            raise GatewayError(503, "No AI provider is available for this request.", "no_provider")

        tried = False
        for provider in allowed:
            if self._time_left() <= 0:
                break
            if not self.breakers[provider.model].allow(self):
                self._skip(provider, "resting after failures")
                continue
            tried = True
            answer = await self._try_provider(provider, may_retry)
            if answer:
                return answer

        if not tried:
            soonest = min(allowed, key=lambda p: self.breakers[p.model].rest_until)
            answer = await self._try_provider(soonest, may_retry=False)
            if answer:
                return answer

        if self._time_left() <= 0 or (self.last_failure and self.last_failure.timed_out):
            raise GatewayError(504, "The AI providers took too long to answer.", "provider_timeout")
        raise GatewayError(502, f"No AI answered. Last: {self.last_failure.reason}", "provider_error")

    def _note(self, provider: Provider, seconds: float, error: str | None, **extra) -> None:
        self.tries.append(
            {
                "provider": provider.name,
                "model": provider.model,
                "purpose": self.purpose,
                "ms": round(seconds * 1000, 1),
                "error": error,
                **extra,
            }
        )

    def _skip(self, provider: Provider, reason: str) -> None:
        # "ignore" keeps an AI that was not asked out of the health numbers.
        self._note(provider, 0, f"skipped: {reason}", ignore=True)

    def _can_do_tools(self, provider: Provider) -> bool:
        uses_tools = self.request.get("tools") or any(
            m.get("tool_calls") or m.get("role") == "tool" for m in self.request["messages"]
        )
        # A caller who names the model gets it, even if we would not choose it for tools.
        return (
            provider.supports_tools
            or not uses_tools
            or provider.model == self.request.get("model")
        )

    def _time_left(self) -> float:
        return self.deadline - time.perf_counter()

    async def _try_provider(self, provider: Provider, may_retry: bool) -> Answer | None:
        breaker = self.breakers[provider.model]
        for attempt in (1, 2):
            try:
                answer = await self._one_try(provider)
            except Failed as failure:
                self.last_failure = failure
                log.warning("trace=%s model=%s %s", self.trace_id, provider.model, failure.reason)
                if failure.counts:
                    breaker.failure()
                else:
                    breaker.release(self)
                if attempt == 2 or not may_retry or not failure.retry or breaker.is_open:
                    return None
                asked_wait = failure.wait
            except BaseException:
                breaker.release(self)
                raise
            else:
                # A stream is judged when it ends, in relay().
                if not self.stream:
                    breaker.success()
                return answer

            # The random part stops many requests from retrying at the same moment.
            pause = max(asked_wait, settings.retry_wait_seconds * random.uniform(0.8, 1.2))
            if pause >= self._time_left():
                return None
            await asyncio.sleep(pause)
            self.waited += pause

    async def _one_try(self, provider: Provider) -> Answer:
        start = time.perf_counter()
        try:
            answer = await self._timed_try(provider)
        except Failed as failure:
            self._note(provider, time.perf_counter() - start, failure.reason)
            raise
        except GatewayError:
            seconds = time.perf_counter() - start
            self._note(provider, seconds, "refused the request (400)", ignore=True)
            raise
        except BaseException as e:
            self._note(provider, time.perf_counter() - start, f"stopped: {type(e).__name__}")
            raise
        self._note(provider, time.perf_counter() - start, None)
        return answer

    async def _timed_try(self, provider: Provider) -> Answer:
        limit = min(settings.try_seconds, self._time_left())
        start = time.perf_counter()
        own_work = self.timing.get("build", "cleaning")
        try:
            async with asyncio.timeout(limit):
                answer = await (self._open_stream(provider) if self.stream else self._ask(provider))
        except (TimeoutError, httpx.TimeoutException):
            # With less than a full try left, being slow is not the provider's fault.
            raise Failed(
                f"{provider.name} took too long.",
                counts=limit == settings.try_seconds,
                timed_out=True,
            ) from None
        except httpx.HTTPError:
            raise Failed(f"Could not reach {provider.name}.", retry=True) from None
        finally:
            own_work = self.timing.get("build", "cleaning") - own_work
            self.waited += time.perf_counter() - start - own_work
        self.times.add(provider.model, self.stream, time.perf_counter() - start)
        return answer

    def _http_request(self, provider: Provider) -> httpx.Request:
        with self.timing.part("build"):
            return self.http.build_request(
                "POST",
                f"{provider.base_url}/chat/completions",
                headers=provider.headers(),
                json=provider.body(self.request),
            )

    def _new_usage(self, provider: Provider) -> Usage:
        usage = Usage(provider.model, self.input_guess)
        self.usages.append(usage)
        return usage

    async def _ask(self, provider: Provider) -> Answer:
        response = await self.http.send(self._http_request(provider))
        if response.status_code != 200:
            raise read_failure(provider, response)
        with self.timing.part("cleaning"):
            try:
                reply = response.json()
            except ValueError:
                raise Failed(f"{provider.name} sent a broken reply.") from None
            if not isinstance(reply, dict):
                raise Failed(f"{provider.name} sent a broken reply.")
            self._new_usage(provider).read(reply)
            answered = has_answer(remove_reasoning(reply))
        if not answered:
            raise Failed(f"{provider.name} sent an empty answer.", counts=False)
        return Answer(provider, reply=reply)

    async def _open_stream(self, provider: Provider) -> Answer:
        """Reads until the first real piece. Until then nothing was sent, so we can still switch."""
        response = await self.http.send(self._http_request(provider), stream=True)
        try:
            if response.status_code != 200:
                await response.aread()
                raise read_failure(provider, response)
            pieces = self._read_pieces(provider, response)
            held = []
            async for piece in pieces:
                held.append(piece)
                if has_answer(piece):
                    return Answer(provider, response=response, pieces=pieces, held=held)
            raise Failed(f"{provider.name} sent an empty answer.", counts=False)
        except BaseException:
            await response.aclose()
            raise

    async def _read_pieces(
        self, provider: Provider, response: httpx.Response
    ) -> AsyncIterator[dict]:
        usage = self._new_usage(provider)
        finished = False
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            text = line[5:].strip()
            if text == "[DONE]":
                return
            with self.timing.part("cleaning"):
                try:
                    piece = json.loads(text)
                except ValueError:
                    raise Failed(f"{provider.name} sent a broken piece.") from None
                if not isinstance(piece, dict) or piece.get("error"):
                    raise Failed(f"{provider.name} sent an error in the stream.")
                usage.read(piece)
                finished = finished or is_finished(piece)
                remove_reasoning(piece)
            yield piece
        if not finished:
            raise Failed(f"{provider.name} ended the stream too early.")

    async def relay(self, answer: Answer) -> AsyncIterator[str]:
        breaker = self.breakers[answer.provider.model]
        try:
            for piece in answer.held:
                self._remember(piece)
                if self._is_visible(piece):
                    yield sse(piece)
            while True:
                async with asyncio.timeout(settings.stream_gap_seconds):
                    piece = await anext(answer.pieces, None)
                if piece is None:
                    break
                self._remember(piece)
                if self._is_visible(piece):
                    yield sse(piece)
            breaker.success()
            self.stream_error = None
            yield "data: [DONE]\n\n"
        except (Failed, TimeoutError, httpx.HTTPError) as problem:
            breaker.failure()
            log.warning(
                "trace=%s model=%s stream broke: %s",
                self.trace_id,
                answer.provider.model,
                type(problem).__name__,
            )
            self.stream_error = "stream_broken"
            self.tries[-1]["error"] = "stopped in the middle of the answer"
            message = f"{answer.provider.name} stopped in the middle of the answer."
            yield sse(
                {"error": {"message": message, "type": "gateway_error", "code": "stream_broken"}}
            )

    def _remember(self, piece: dict) -> None:
        self.text.add(piece)
        if self.whole:
            self.whole.add(piece)

    def _is_visible(self, piece: dict) -> bool:
        """Hides pieces with only reasoning, and the token count if the caller did not ask."""
        if not self.wants_usage and "usage" in piece:
            del piece["usage"]
            if not piece.get("choices"):
                return False
        return not is_blank(piece)

    async def close(self, answer: Answer) -> None:
        self.breakers[answer.provider.model].release(self)
        await answer.response.aclose()


def sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def read_failure(provider: Provider, response: httpx.Response) -> Exception:
    status = response.status_code
    reason = f"{provider.name} answered with {status}."
    if status in (400, 422):
        code, message = read_error(response)
        if (provider.name, code) in SWITCH_ON_400:
            return Failed(f"{reason} ({code})", counts=False)
        return GatewayError(400, f"{provider.name} refused the request: {message}", "bad_request")
    if status == 429:
        wait = retry_after(response)
        return Failed(reason, retry=wait <= MAX_RETRY_AFTER, wait=wait)
    if status >= 500:
        return Failed(reason, retry=True)
    # 413 means this request is too big for this provider, which says nothing about its health.
    return Failed(reason, counts=status != 413)


def read_error(response: httpx.Response) -> tuple[str, str]:
    try:
        data = response.json()
    except ValueError:
        return "", "no details"
    if isinstance(data, list) and data:  # Gemini wraps its errors in a list.
        data = data[0]
    if not isinstance(data, dict):
        return "", "no details"
    error = data.get("error")
    if not isinstance(error, dict):
        error = data
    return str(error.get("code", "")), str(error.get("message", "no details"))[:300]


def retry_after(response: httpx.Response) -> float:
    try:
        return max(0.0, float(response.headers.get("retry-after", 0)))
    except ValueError:  # The header may also be a date.
        return MAX_RETRY_AFTER + 1
