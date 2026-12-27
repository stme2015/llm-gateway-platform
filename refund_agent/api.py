import re
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from gateway.errors import GatewayError, error
from refund_agent.agent import Chat, answer
from refund_agent.orders import list_orders, today

router = APIRouter(prefix="/api/refund")

PUBLIC_VISITOR = "public"
MAX_LETTERS = 2000
MAX_HISTORY = 20
_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


def _is_text(value) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= MAX_LETTERS


def read_chat(body) -> tuple[str, list[dict], str, str]:
    """Returns the message, the history, the visitor and the session."""
    if not isinstance(body, dict) or not _is_text(body.get("message")):
        raise GatewayError(
            400, f"'message' must be a text of 1 to {MAX_LETTERS} letters.", "invalid_message"
        )
    history = body.get("history") or []
    # Only plain chat text is accepted, so a browser cannot send a fake tool result.
    if not isinstance(history, list) or len(history) > MAX_HISTORY or not all(
        isinstance(m, dict)
        and set(m) == {"role", "content"}
        and m["role"] in ("user", "assistant")
        and _is_text(m["content"])
        for m in history
    ):
        raise GatewayError(
            400,
            f"'history' may hold up to {MAX_HISTORY} messages with only a role"
            " (user or assistant) and a content text.",
            "invalid_history",
        )
    ids = []
    for name, default in (("visitor", PUBLIC_VISITOR), ("session", uuid.uuid4().hex)):
        value = body.get(name) or default
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise GatewayError(
                400, f"'{name}' may hold up to 64 letters, numbers and dashes.", f"invalid_{name}"
            )
        ids.append(value)
    return body["message"], history, *ids


@router.get("/orders")
async def sample_orders(request: Request):
    return {"orders": await list_orders(request.app.state.db, today())}


@router.post("/chat")
async def refund_chat(request: Request):
    try:
        try:
            body = await request.json()
        except ValueError:
            raise GatewayError(400, "The body is not valid JSON.", "invalid_json") from None
        message, history, visitor, session = read_chat(body)
    except GatewayError as e:
        return error(e.status, e.message, e.code)

    state = request.app.state
    chat = Chat(session, visitor, today())
    key = request.headers.get("authorization") or f"Bearer {state.demo_key}"
    chaos = request.headers.get("x-tomato-chaos")
    await answer(state.agent_http, state.db, chat, message, history, key, chaos)
    return JSONResponse(chat.as_data(), status_code=chat.status)
