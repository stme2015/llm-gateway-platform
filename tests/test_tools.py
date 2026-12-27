import asyncio
from dataclasses import replace

import httpx
import pytest

from gateway import providers
from gateway.calls import GatewayError
from gateway.providers import NO_SIGNATURE
from gateway.routing import Times, make_order
from tests.fakes import (
    ALL, BIG, GEMINI, GNANI, QUESTION, SARVAM, SMALL, FakeAIs, answer, new_call, team_headers,
)

TOOLS = [{"type": "function", "function": {"name": "find_order", "parameters": {}}}]
SIGNED = {"google": {"thought_signature": "fake-signature"}}


def tool_call(**extra):
    function = {"name": "find_order", "arguments": "{}"}
    return {"id": "call_1", "type": "function", "function": function, **extra}


def chat(gateway, body, chaos=None):
    headers = team_headers(**({"X-Tomato-Chaos": f"fail-provider={chaos}"} if chaos else {}))
    r = gateway.post("/v1/chat/completions", json=body, headers=headers)
    assert r.status_code == 200
    return r.headers["x-tomato-provider"], r.json()["choices"][0]["message"]


def next_turn(message):
    result = {"role": "tool", "tool_call_id": "call_1", "content": "order found"}
    return {
        "model": "auto", "tools": TOOLS, "messages": [*QUESTION["messages"], message, result]
    }


def test_tool_chat_starts_on_groq_and_continues_on_gemini(gateway):
    ais = FakeAIs(big=answer(None, tool_calls=[tool_call()], reasoning="secret"))
    gateway.app.state.http = ais.http()
    name, message = chat(gateway, {**QUESTION, "tools": TOOLS})
    assert name == "groq" and message["tool_calls"] and "reasoning" not in message

    name, _ = chat(gateway, next_turn(message), chaos="groq")
    assert name == "gemini"
    assert ais.requests[-1]["messages"][1]["tool_calls"] == [tool_call(extra_content=NO_SIGNATURE)]
    assert ais.requests[-1]["tools"] == TOOLS


def test_tool_chat_starts_on_gemini_and_continues(gateway):
    signed = answer(None, tool_calls=[tool_call(extra_content=SIGNED)])
    ais = FakeAIs(gemini=signed)
    gateway.app.state.http = ais.http()
    name, message = chat(gateway, {**QUESTION, "tools": TOOLS}, chaos="groq")
    assert name == "gemini" and message["tool_calls"][0]["extra_content"] == SIGNED

    assert chat(gateway, next_turn(message), chaos="groq")[0] == "gemini"
    assert ais.requests[-1]["messages"][1]["tool_calls"] == [tool_call(extra_content=SIGNED)]

    assert chat(gateway, next_turn(message))[0] == "groq"
    assert ais.requests[-1]["messages"][1]["tool_calls"] == [tool_call()]


def test_only_the_first_call_of_a_message_gets_the_placeholder():
    message = {"role": "assistant", "tool_calls": [tool_call(), tool_call()]}
    calls = GEMINI.body({"messages": [message]})["messages"][0]["tool_calls"]
    assert calls == [tool_call(extra_content=NO_SIGNATURE), tool_call()]
    assert message["tool_calls"] == [tool_call(), tool_call()]


def test_reasoning_effort_for_each_model():
    efforts = [p.body({"messages": [], "reasoning_effort": "high"}).get("reasoning_effort")
               for p in (BIG, SMALL, GEMINI, SARVAM, GNANI)]
    assert efforts == ["medium", "low", None, None, None]


@pytest.mark.parametrize("sent, used", [({"max_tokens": 50}, 600), ({"max_tokens": 900}, 900)])
def test_gnani_token_minimum(sent, used):
    assert GNANI.body({"messages": [], **sent})["max_tokens"] == used
    assert BIG.body({"messages": [], **sent})["max_tokens"] == sent["max_tokens"]
    assert "max_tokens" not in GNANI.body({"messages": []})


def test_gnani_is_the_last_backup_for_tools():
    down = {name: httpx.Response(401) for name in ("big", "small", "gemini", "sarvam")}
    ais = FakeAIs(**down)
    request = {**QUESTION, "tools": TOOLS}
    order = make_order(ALL, "auto", "best_quality", Times(), False)
    assert asyncio.run(new_call(ais, request).run(order)).provider == GNANI
    assert ais.models == [p.model for p in (BIG, GEMINI, SMALL, SARVAM, GNANI)]


def test_real_gnani_setting_allows_tools():
    assert all(p.supports_tools for p in providers._ALL if p.name == "gnani")


def test_ai_without_tool_support_gets_tools_only_when_named():
    no_tools = replace(GNANI, supports_tools=False)
    request = {**QUESTION, "tools": TOOLS}
    with pytest.raises(GatewayError) as e:
        asyncio.run(new_call(FakeAIs(), request).run([no_tools]))
    assert e.value.status == 503

    named = {**request, "model": GNANI.model}
    assert asyncio.run(new_call(FakeAIs(), named).run([no_tools])).provider == no_tools
