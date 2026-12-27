"""Checks that an answer is JSON and fits the caller's schema."""

import json
import re
from itertools import islice

from jsonschema.exceptions import SchemaError
from jsonschema.validators import Draft202012Validator, validator_for
from referencing import Registry

from gateway.errors import GatewayError

MAX_ERRORS = 5
_FENCE = re.compile(r"\s*```(?:json)?\s*(.*?)\s*```\s*", re.S | re.I)


def _bad_schema(reason: str) -> GatewayError:
    return GatewayError(400, f"The JSON schema cannot be used: {reason}", "invalid_schema")


def _outside_links(value) -> bool:
    if isinstance(value, dict):
        for name in ("$ref", "$dynamicRef"):
            if isinstance(value.get(name), str) and not value[name].startswith("#"):
                return True
        return any(_outside_links(item) for item in value.values())
    return isinstance(value, list) and any(_outside_links(item) for item in value)


class Schema:
    def __init__(self, rules: dict):
        self.rules = rules
        try:
            kind = validator_for(rules, default=Draft202012Validator)
            kind.check_schema(rules)
            if _outside_links(rules):
                raise _bad_schema("links to other addresses are not allowed.")
            # An empty registry stops the library from opening web addresses.
            self.validator = kind(rules, registry=Registry())
        except SchemaError as e:
            raise _bad_schema(e.message[:200]) from None
        except (TypeError, ValueError, RecursionError):
            raise _bad_schema("it is not a valid schema.") from None

    def add_to(self, request: dict) -> dict:
        """Asks for JSON in words, because not every provider supports response_format."""
        rule = (
            "Answer only with JSON that fits this JSON schema, with no other text: "
            + json.dumps(self.rules, ensure_ascii=False)
        )
        first, *rest = request["messages"]
        if first.get("role") in ("system", "developer"):
            old = first.get("content")
            if isinstance(old, list):
                new = [*old, {"type": "text", "text": rule}]
            else:
                new = f"{old}\n\n{rule}" if old else rule
            messages = [{**first, "content": new}, *rest]
        else:
            messages = [{"role": "system", "content": rule}, first, *rest]
        kept = {k: v for k, v in request.items() if k not in ("response_format", "stream_options")}
        return {**kept, "messages": messages, "stream": False}

    def find_errors(self, reply: dict) -> tuple[str, str] | None:
        """Returns the wrong text and what is wrong with it, or None if all is good."""
        for choice in reply.get("choices") or []:
            message = choice.get("message") or {}
            if message.get("tool_calls") or message.get("refusal"):
                continue
            text = str(message.get("content") or "")
            fenced = _FENCE.fullmatch(text)
            if fenced:
                text = message["content"] = fenced[1]
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                return text, "It is not valid JSON."
            try:
                errors = [
                    f"{e.json_path}: {e.message[:200]}"
                    for e in islice(self.validator.iter_errors(data), MAX_ERRORS)
                ]
            except Exception:
                # Some mistakes in a schema, such as a missing definition, show only when used.
                raise _bad_schema("a rule in it does not work.") from None
            if errors:
                return text, "\n".join(errors)
        return None

    @staticmethod
    def ask_repair(request: dict, text: str, errors: str) -> dict:
        ask = f"That answer is wrong:\n{errors}\nSend only the corrected JSON."
        repair = [{"role": "assistant", "content": text}, {"role": "user", "content": ask}]
        return {**request, "messages": [*request["messages"], *repair]}


def read_schema(request: dict) -> Schema | None:
    wanted = request.get("response_format")
    kind = wanted.get("type") if isinstance(wanted, dict) else None
    if kind == "json_object":
        return Schema({"type": "object"})
    if kind != "json_schema":
        return None
    details = wanted.get("json_schema")
    rules = details.get("schema") if isinstance(details, dict) else None
    if not isinstance(rules, dict):
        raise _bad_schema("'response_format.json_schema.schema' must be an object.")
    return Schema(rules)


def as_pieces(reply: dict, with_usage: bool) -> list[dict]:
    """Turns a full reply into the pieces of a stream."""
    base = {k: reply[k] for k in ("id", "created", "model") if k in reply}
    base["object"] = "chat.completion.chunk"
    starts, ends = [], []
    for number, choice in enumerate(reply.get("choices") or []):
        delta = dict(choice.get("message") or {})
        if delta.get("tool_calls"):
            delta["tool_calls"] = [{"index": i, **c} for i, c in enumerate(delta["tool_calls"])]
        index = choice.get("index", number)
        starts.append({"index": index, "delta": delta, "finish_reason": None})
        end = choice.get("finish_reason") or "stop"
        ends.append({"index": index, "delta": {}, "finish_reason": end})
    pieces = [{**base, "choices": starts}, {**base, "choices": ends}]
    if with_usage and reply.get("usage"):
        pieces.append({**base, "choices": [], "usage": reply["usage"]})
    return pieces
