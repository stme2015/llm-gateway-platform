from dataclasses import dataclass, field

from gateway.clean import REASONING_FIELDS
from shared.settings import settings

GNANI_MIN_TOKENS = 600
# Gemini rejects an earlier tool call that has no signature, unless it is given this value.
NO_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    api_key: str
    model: str
    extra_headers: dict[str, str] = field(default_factory=dict)
    reasoning_effort: str | None = None
    supports_tools: bool = True

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", **self.extra_headers}

    def body(self, request: dict) -> dict:
        # Gnani streams unless "stream" is sent explicitly, so it is always included.
        body = {**request, "model": self.model, "stream": bool(request.get("stream"))}
        if body["stream"]:
            # Without this most providers do not send a token count for a stream.
            sent = body.get("stream_options")
            sent = sent if isinstance(sent, dict) else {}
            body["stream_options"] = {**sent, "include_usage": True}
        else:
            body.pop("stream_options", None)
        body["messages"] = [self._message(m) for m in request.get("messages", [])]

        body.pop("reasoning_effort", None)
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort

        if self.name == "gnani":
            for name in ("max_tokens", "max_completion_tokens"):
                if isinstance(body.get(name), int):
                    body[name] = max(body[name], GNANI_MIN_TOKENS)
        return body

    def _message(self, message: dict) -> dict:
        message = {k: v for k, v in message.items() if k not in REASONING_FIELDS}
        calls = message.get("tool_calls")
        if self.name == "gemini":
            # Gemini signs only the first of several calls made together.
            if calls and not _has_signature(calls[0]):
                message["tool_calls"] = [{**calls[0], "extra_content": NO_SIGNATURE}, *calls[1:]]
            return message

        message.pop("extra_content", None)
        if calls:
            message["tool_calls"] = [
                {k: v for k, v in call.items() if k != "extra_content"} for call in calls
            ]
        return message


def _has_signature(call: dict) -> bool:
    extra = call.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    return isinstance(google, dict) and bool(google.get("thought_signature"))


_GROQ_URL = "https://api.groq.com/openai/v1"

_ALL = [
    Provider(
        "groq", _GROQ_URL, settings.groq_api_key, settings.groq_model, reasoning_effort="medium"
    ),
    Provider(
        "groq", _GROQ_URL, settings.groq_api_key, settings.groq_small_model, reasoning_effort="low"
    ),
    Provider(
        "gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        settings.gemini_api_key,
        settings.gemini_model,
    ),
    Provider("sarvam", "https://api.sarvam.ai/v1", settings.sarvam_api_key, settings.sarvam_model),
    Provider(
        "gnani",
        "https://api.vachana.ai/v1",
        settings.gnani_api_key,
        settings.gnani_model,
        # Gnani reads the key from this header and ignores Authorization.
        {"X-API-Key-ID": settings.gnani_api_key},
    ),
]


def ready_providers() -> list[Provider]:
    return [p for p in _ALL if p.api_key and p.model]


def provider_names() -> list[str]:
    # Two models can share a provider name, so repeated names are removed.
    return list(dict.fromkeys(p.name for p in ready_providers()))
