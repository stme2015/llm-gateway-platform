# "channel" is how Groq marks which pieces of a stream are reasoning.
REASONING_FIELDS = ("reasoning", "reasoning_content", "reasoning_details", "channel")


def _parts(data: dict) -> list[dict]:
    # A normal reply has "message" in each choice, a streamed piece has "delta".
    parts = []
    for choice in data.get("choices") or []:
        for name in ("message", "delta"):
            if isinstance(choice.get(name), dict):
                parts.append(choice[name])
    return parts


def remove_reasoning(data: dict) -> dict:
    for part in _parts(data):
        for name in REASONING_FIELDS:
            part.pop(name, None)
    return data


def has_answer(data: dict) -> bool:
    for part in _parts(data):
        content = part.get("content")
        if isinstance(content, str):
            content = content.strip()
        if content or part.get("tool_calls") or part.get("refusal"):
            return True
    return False


def is_finished(data: dict) -> bool:
    return any(choice.get("finish_reason") for choice in data.get("choices") or [])


def is_blank(data: dict) -> bool:
    """True for a streamed piece that held only reasoning."""
    if not data.get("choices") or data.get("usage") or is_finished(data):
        return False
    return not any(value is not None for part in _parts(data) for value in part.values())
