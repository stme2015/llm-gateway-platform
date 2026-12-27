import json
import math
from dataclasses import dataclass

# English is about 4 bytes per token. Dividing by 3 guesses a little high on purpose.
BYTES_PER_TOKEN = 3
DEFAULT_OUTPUT_GUESS = 1000


def tokens_in(byte_count: int) -> int:
    return math.ceil(byte_count / BYTES_PER_TOKEN)


def guess_output(request: dict) -> int:
    for name in ("max_completion_tokens", "max_tokens"):
        value = request.get(name)
        if type(value) is int and value > 0:
            return value
    return DEFAULT_OUTPUT_GUESS


def _count(value) -> int:
    return value if type(value) is int and value > 0 else 0


@dataclass
class Usage:
    """Tokens used by one try at one model."""

    model: str
    input_guess: int
    input_tokens: int = 0
    output_tokens: int = 0
    reported: bool = False
    seen_bytes: int = 0

    def read(self, data: dict) -> None:
        """Reads a whole reply or one streamed piece, before reasoning is removed."""
        usage = data.get("usage")
        if isinstance(usage, dict):
            # Some providers repeat a growing total, so the last one replaces the others.
            self.input_tokens = _count(usage.get("prompt_tokens"))
            # Hidden reasoning may be only in the total, and it is paid for as output.
            self.output_tokens = max(
                _count(usage.get("completion_tokens")),
                _count(usage.get("total_tokens")) - self.input_tokens,
            )
            self.reported = True
        for choice in data.get("choices") or []:
            part = choice.get("message") or choice.get("delta") or {}
            for name, value in part.items():
                if value and name != "role":
                    text = value if isinstance(value, str) else json.dumps(value)
                    self.seen_bytes += len(text.encode())

    @property
    def tokens(self) -> tuple[int, int]:
        if self.reported:
            return self.input_tokens, self.output_tokens
        if self.seen_bytes:
            return self.input_guess, tokens_in(self.seen_bytes)
        return 0, 0
