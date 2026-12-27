import json

import httpx
import pytest

from gateway.prices import cost
from tests.fakes import ALL, BIG, GEMINI, FakeAIs, answer, team_headers, usage
from tests.test_topics import counted

PATH = "/v1/chat/completions"
RULES = {
    "type": "object",
    "properties": {"refund": {"type": "boolean"}, "amount": {"type": "integer"}},
    "required": ["refund"],
}
GOOD, BAD = '{"refund": true}', '{"refund": "maybe"}'


def body(rules=RULES, **extra):
    wanted = {"type": "json_schema", "json_schema": {"name": "decision", "schema": rules}}
    messages = [{"role": "user", "content": "Refund?"}]
    return {"model": "auto", "messages": messages, "response_format": wanted, **extra}


def one_by_one(*replies):
    left = list(replies)
    return lambda: left.pop(0)


def ask(gateway, request, headers=None, **by_name):
    ais = FakeAIs(**by_name)
    gateway.app.state.http = ais.http()
    return gateway.post(PATH, json=request, headers=headers or team_headers()), ais


def content(r):
    return r.json()["choices"][0]["message"]["content"]


def test_a_good_answer_needs_one_call(gateway):
    r, ais = ask(gateway, body(), big=answer(GOOD))
    assert content(r) == GOOD and len(ais.requests) == 1
    sent = ais.requests[0]
    assert "response_format" not in sent and '"refund"' in sent["messages"][0]["content"]


def test_the_rules_join_an_existing_system_message(gateway):
    messages = [{"role": "system", "content": "Be kind."}, {"role": "user", "content": "x"}]
    _, ais = ask(gateway, body(messages=messages), big=answer(GOOD))
    sent = ais.requests[0]["messages"]
    assert len(sent) == 2 and sent[0]["content"].startswith("Be kind.\n\nAnswer only")


def test_marks_around_the_json_are_removed(gateway):
    r, ais = ask(gateway, body(), big=answer(f"```json\n{GOOD}\n```"))
    assert content(r) == GOOD and len(ais.requests) == 1


@pytest.mark.parametrize("bad", [BAD, "not json", "{}"])
def test_a_wrong_answer_is_repaired_once(gateway, bad):
    headers = team_headers()
    replies = one_by_one(answer(bad, usage(10, 5)), answer(GOOD, usage(20, 6)))
    r, ais = ask(gateway, body(), headers, big=replies)
    assert content(r) == GOOD and ais.models == [BIG.model, BIG.model]
    *_, wrong, repair = ais.requests[1]["messages"]
    assert wrong == {"role": "assistant", "content": bad}
    assert "That answer is wrong" in repair["content"]
    money = cost(BIG.model, 10, 5) + cost(BIG.model, 20, 6)
    assert counted(gateway, headers) == (41, money, 0)


def test_two_wrong_answers_end_with_an_error(gateway):
    headers = team_headers()
    r, ais = ask(gateway, body(), headers, big=lambda: answer(BAD, usage(10, 5)))
    assert r.status_code == 502 and r.json()["error"]["code"] == "schema_failed"
    assert len(ais.requests) == 2
    assert counted(gateway, headers)[0] == 30


def test_a_backup_can_do_the_repair(gateway):
    failed = [httpx.Response(500), httpx.Response(500)]
    r, _ = ask(gateway, body(), big=one_by_one(answer(BAD), *failed), gemini=answer(GOOD))
    assert content(r) == GOOD and r.headers["x-tomato-fallback"] == "true"


def test_a_stream_waits_for_the_check(gateway):
    request = body(stream=True, stream_options={"include_usage": True})
    r, ais = ask(gateway, request, big=one_by_one(answer(BAD), answer(GOOD, usage(9, 3))))
    assert r.headers["content-type"].startswith("text/event-stream")
    assert [sent["stream"] for sent in ais.requests] == [False, False]
    assert "maybe" not in r.text
    *lines, last = [x.removeprefix("data: ") for x in r.text.split("\n\n") if x]
    pieces = [json.loads(line) for line in lines]
    assert last == "[DONE]" and pieces[0]["choices"][0]["delta"]["content"] == GOOD
    assert pieces[1]["choices"][0]["finish_reason"] == "stop"
    assert pieces[2]["usage"] == usage(9, 3)


def test_a_stream_that_stays_wrong_is_a_normal_error(gateway):
    r, _ = ask(gateway, body(stream=True), big=lambda: answer(BAD))
    assert r.status_code == 502 and r.json()["error"]["code"] == "schema_failed"


def test_json_object_checks_only_the_form(gateway):
    request = body()
    request["response_format"] = {"type": "json_object"}
    r, ais = ask(gateway, request, big=one_by_one(answer("[1]"), answer('{"a": 1}')))
    assert content(r) == '{"a": 1}' and len(ais.requests) == 2


@pytest.mark.parametrize("stream", [False, True])
def test_a_tool_call_is_not_checked(gateway, stream):
    call = {"id": "c1", "type": "function", "function": {"name": "find", "arguments": "{}"}}
    r, ais = ask(gateway, body(stream=stream), big=answer(None, tool_calls=[call]))
    assert r.status_code == 200 and "find" in r.text and len(ais.requests) == 1


@pytest.mark.parametrize(
    "rules",
    [
        {"type": "nonsense"},
        "text",
        {"$ref": "http://127.0.0.1:1/schema.json"},
        {"$schema": ["x"]},
    ],
)
def test_a_bad_schema_is_a_400_before_any_call(gateway, rules):
    r, ais = ask(gateway, body(rules))
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_schema"
    assert ais.requests == []


def test_a_mistake_that_shows_only_when_used_is_a_400(gateway):
    r, _ = ask(gateway, body({"$ref": "#/$defs/missing"}), big=answer(GOOD))
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_schema"


def test_schema_works_on_every_provider(gateway):
    names = {"groq": "big", "gemini": "gemini", "sarvam": "sarvam", "gnani": "gnani"}
    for provider in (BIG, GEMINI, *ALL[3:]):
        request = body(model=provider.model)
        r, _ = ask(gateway, request, **{names[provider.name]: answer(GOOD)})
        assert content(r) == GOOD and r.headers["x-tomato-provider"] == provider.name
