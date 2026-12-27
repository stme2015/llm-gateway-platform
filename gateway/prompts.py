import re
import time

import asyncpg

from gateway.errors import GatewayError
from shared.settings import settings

NAME = re.compile(r"[a-z0-9-]{1,64}")
VARIABLE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
MAX_VERSION = 1_000_000


class Prompts:
    """Finds a prompt, and remembers it for a few seconds."""

    def __init__(self, db: asyncpg.Pool, clock=time.monotonic):
        self.db = db
        self.clock = clock
        self.saved = {}

    async def find(self, name: str, version: int | None) -> asyncpg.Record | None:
        """Without a version, returns the live one."""
        prompt, until = self.saved.get((name, version), (None, 0))
        if prompt is not None and self.clock() < until:
            return prompt
        if version is None:
            prompt = await self.db.fetchrow(
                "SELECT p.name, p.version, p.text FROM prompt_labels l"
                " JOIN prompts p ON p.name = l.name AND p.version = l.version"
                " WHERE l.name = $1 AND l.label = 'live'",
                name,
            )
        else:
            prompt = await self.db.fetchrow(
                "SELECT name, version, text FROM prompts WHERE name = $1 AND version = $2",
                name, version,
            )
        # Unknown names are not saved, or a caller could fill the memory with them.
        if prompt is not None:
            until = self.clock() + settings.prompt_memory_seconds
            self.saved[(name, version)] = (prompt, until)
        return prompt


def fill(text: str, variables: dict) -> str:
    missing = sorted({name for name in VARIABLE.findall(text) if name not in variables})
    if missing:
        raise GatewayError(
            400, f"The prompt needs these variables: {', '.join(missing)}.", "missing_variable"
        )
    # One pass only, so a value that contains {{...}} is not filled in again.
    return VARIABLE.sub(lambda m: str(variables[m[1]]), text)


def read_wish(wish) -> tuple[str, int | None, dict]:
    """Checks the "prompt" field of a request."""
    if not isinstance(wish, dict) or not NAME.fullmatch(str(wish.get("name"))):
        raise GatewayError(400, "'prompt' needs a 'name'.", "invalid_prompt")
    version = wish.get("version")
    if version is not None and (type(version) is not int or not 1 <= version <= MAX_VERSION):
        raise GatewayError(400, "'prompt.version' must be a whole number.", "invalid_prompt")
    variables = wish.get("variables") or {}
    if not isinstance(variables, dict) or not all(
        isinstance(value, (str, int, float)) for value in variables.values()
    ):
        raise GatewayError(
            400, "'prompt.variables' must hold only texts and numbers.", "invalid_prompt"
        )
    return wish["name"], version, variables


async def add_prompt(prompts: Prompts, request: dict) -> tuple[dict, asyncpg.Record]:
    """Puts the filled prompt in front of the messages, as the system message."""
    name, version, variables = read_wish(request["prompt"])
    prompt = await prompts.find(name, version)
    if prompt is None:
        raise GatewayError(400, "There is no such prompt or version.", "unknown_prompt")
    system = {"role": "system", "content": fill(prompt["text"], variables)}
    rest = {k: v for k, v in request.items() if k != "prompt"}
    return {**rest, "messages": [system, *request["messages"]]}, prompt
