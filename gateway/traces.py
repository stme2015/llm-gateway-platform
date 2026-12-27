import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

import redis.asyncio as redis
from redis.exceptions import RedisError

from gateway.prices import cost
from gateway.privacy import hide
from gateway.usage import Usage
from shared.settings import settings

log = logging.getLogger("gateway")

KEEP_LETTERS = 300
# Text is hidden before it is cut to its final length. It is first cut here, to save time.
READ_LETTERS = 2000
# A private detail may be cut in half at the end of the first cut, so the end is thrown away.
UNSAFE_END = 200
SESSION_LETTERS = 100
BATCH = 50
STOP_SECONDS = 3
MAX_PAUSE = 15


def clean(text: str) -> str:
    """Postgres refuses a zero byte and half of a two-part letter."""
    return text.encode("utf-8", "replace").decode().replace("\0", "")


def shorten(text: str) -> str:
    hidden, _ = hide(text[:READ_LETTERS])
    if len(text) > READ_LETTERS:
        hidden = hidden[:-UNSAFE_END]
    return clean(hidden)[:KEEP_LETTERS]


class AnswerText:
    """Collects the start of an answer, from one reply or from many streamed pieces."""

    def __init__(self):
        self.content = ""
        self.tools: dict[int, list[str]] = {}

    def add(self, data: dict) -> None:
        for choice in (data.get("choices") or [])[:1]:
            part = choice.get("message") or choice.get("delta") or {}
            if isinstance(part.get("content"), str) and len(self.content) <= READ_LETTERS:
                self.content += part["content"]
            for i, call in enumerate(part.get("tool_calls") or []):
                function = call.get("function") or {}
                tool = self.tools.setdefault(call.get("index", i), ["", ""])
                for n, name in enumerate(("name", "arguments")):
                    if len(tool[n]) <= READ_LETTERS:
                        tool[n] += str(function.get(name) or "")

    def short(self) -> str:
        tools = [f"{name}({arguments})" for name, arguments in self.tools.values()]
        return shorten("\n".join([self.content, *tools] if self.content else tools))


@dataclass
class Trace:
    """What is remembered about one customer request."""

    id: str
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    started: float = field(default_factory=time.perf_counter)
    team_id: int | None = None
    team: str = ""
    policy: str | None = None
    provider: str | None = None
    model: str | None = None
    tries: list[dict] = field(default_factory=list)
    usages: list[Usage] = field(default_factory=list)
    overhead_ms: float = 0
    overhead_parts: dict = field(default_factory=dict)
    fallback: bool | None = None
    stream: bool = False
    status: int = 0
    error: str | None = None
    hidden: int = 0
    # Empty means the cache was not used.
    cache_hit: bool | None = None
    session: str | None = None
    question: str | None = None
    prompt: str | None = None
    prompt_version: int | None = None
    answer: AnswerText = field(default_factory=AnswerText)

    def set_session(self, header: str | None) -> None:
        if header:
            self.session = clean(hide(header)[0])[:SESSION_LETTERS]

    def as_data(self) -> dict:
        same = (
            "id", "created_at", "team_id", "team", "policy", "provider", "model", "tries",
            "fallback", "stream", "status", "error", "hidden", "cache_hit", "session", "question",
            "prompt", "prompt_version",
        )
        return {
            **{name: getattr(self, name) for name in same},
            "input_tokens": sum(u.tokens[0] for u in self.usages),
            "output_tokens": sum(u.tokens[1] for u in self.usages),
            "cost_micro_inr": sum(cost(u.model, *u.tokens) for u in self.usages),
            "total_ms": round((time.perf_counter() - self.started) * 1000, 1),
            "overhead_ms": round(self.overhead_ms, 2),
            "overhead_parts": {k: round(v, 2) for k, v in self.overhead_parts.items()},
            "answer": self.answer.short() or None,
        }


class Traces:
    """Keeps finished traces in memory, and sends them to Redis in the background."""

    def __init__(self, connection: redis.Redis):
        self.redis = connection
        self.list = asyncio.Queue(maxsize=settings.trace_list_length)
        self.dropped = 0
        self.task = asyncio.create_task(self._send_forever())

    def add(self, trace: Trace) -> None:
        """Never waits and never fails, because a customer must not notice a trace problem."""
        # A stranger without a key must not be able to fill the database.
        if trace.team_id is None:
            return
        try:
            self.list.put_nowait(trace.as_data())
        except asyncio.QueueFull:
            self.dropped += 1
            if self.dropped == 1:
                log.error("The trace list is full. Traces are dropped.")
        except Exception as e:
            self.dropped += 1
            log.error("trace=%s could not be made: %s", trace.id, type(e).__name__)

    async def _send_forever(self) -> None:
        while True:
            batch = [await self.list.get()]
            while len(batch) < BATCH and not self.list.empty():
                batch.append(self.list.get_nowait())
            entries = [{"trace": json.dumps(data)} for data in batch]
            if self.dropped:
                now = datetime.now(timezone.utc).isoformat()
                note = {"id": uuid.uuid4().hex, "created_at": now, "count": self.dropped}
                entries.append({"dropped": json.dumps(note)})
                self.dropped = 0
            await self._send(entries)
            for _ in batch:
                self.list.task_done()

    async def _send(self, entries: list[dict]) -> None:
        pause = 1
        while True:
            try:
                async with self.redis.pipeline(transaction=False) as pipe:
                    for entry in entries:
                        pipe.xadd(
                            settings.trace_stream,
                            entry,
                            maxlen=settings.trace_stream_length,
                            approximate=True,
                        )
                    await pipe.execute()
                return
            except RedisError as e:
                # Sending an entry twice is harmless: the worker saves each ID once.
                log.error("Traces wait, Redis failed: %s", type(e).__name__)
            await asyncio.sleep(pause)
            pause = min(pause * 2, MAX_PAUSE)

    async def stop(self) -> None:
        try:
            async with asyncio.timeout(STOP_SECONDS):
                await self.list.join()
        except TimeoutError:
            log.error("Stopped with %s traces not sent.", self.list.qsize())
        self.task.cancel()
