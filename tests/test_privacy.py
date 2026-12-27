import json
import logging

import httpx
import pytest

from gateway.privacy import hide, hide_request
from tests.fakes import FakeAIs, team_headers

PATH = "/v1/chat/completions"

PHONES = [
    "9876543210",
    "+91 98765 43210",
    "+91-98765-43210",
    "09876543210",
    "919876543210",
    "98 76 54 32 10",
    "9 8 7 6 5 4 3 2 1 0",
    "080-41234567",
    "+44 20 7946 0958",
    "९८७६५४३२१०",
    "९८७६५ ४३२१०",
    "nau aath saat chhe paanch char teen do ek shunya",
    "nau, aath, saat, che, panch, chaar, tin, do, ek, zero",
    "Nine eight seven six five four three two one zero",
    "double nine eight seven six five four three two one",
    "ninety eight seventy six fifty four thirty two ten",
    "नौ आठ सात छह पांच चार तीन दो एक शून्य",
    "nau 8 saat 6 paanch 4 teen 2 ek 0",
]
AADHAARS = [
    "1234 5678 9012",
    "1234-5678-9012",
    "123456789012",
    "१२३४ ५६७८ ९०१२",
    "ek do teen char paanch chhe saat aath nau shunya ek do",
    "एक दो तीन चार पांच छह सात आठ नौ शून्य एक दो",
]
PANS = [
    "ABCDE1234F",
    "abcde1234f",
    "ABCDE 1234 F",
    "ABCDE१२३४F",
    "ABCDE ek do teen char F",
    "a b c d e one two three four f",
]
EXAMPLES = [
    *((text, "[PHONE]") for text in PHONES),
    *((text, "[AADHAAR]") for text in AADHAARS),
    *((text, "[PAN]") for text in PANS),
    ("a.b+c@mail.co.in", "[EMAIL]"),
]


@pytest.mark.parametrize("text, label", EXAMPLES)
def test_details_are_hidden(text, label):
    assert hide(text) == (label, 1)
    assert hide(f"Hello, {text}, thanks") == (f"Hello, {label}, thanks", 1)


@pytest.mark.parametrize(
    "text",
    [
        "do pizza",
        "mujhe do pizza aur teen coke chahiye",
        "aath baje do log aayenge",
        "मुझे दो पिज़्ज़ा और तीन कोक चाहिए",
        "paanch sau rupaye",
        "order 42",
        "ORD-101",
        "order id ORD-101",
        "order id 1234567890",
        "order number is 987654321012",
        '{"order_id": "ORD-101"}',
        "₹500 and ₹5000",
        "₹1,29,999",
        "Rs. 9876543210",
        "pin 560001",
        "2026-12-27 10:30",
        "27-12-2026 1030",
        "550e8400-e29b-41d4-a716-446655440000",
        "1 2 3 4 5 6 7 8 9 10 11 12",
        "one two three four five six seven eight nine ten eleven twelve",
        "77.59456612",
    ],
)
def test_normal_text_stays(text):
    assert hide(text) == (text, 0)


@pytest.mark.parametrize("number", ["9876543210", "8123456789", "7012345678", "6000000001"])
@pytest.mark.parametrize("before", ["order ", "order id ", "order #", "ORD-", "invoice ", "txn: "])
def test_a_mobile_number_is_hidden_even_after_an_id_word(before, number):
    assert hide(before + number) == (before + "[PHONE]", 1)


def test_a_mobile_number_is_hidden_in_an_order_field():
    assert hide('{"order_id": "9876543210"}') == ('{"order_id": "[PHONE]"}', 1)


def test_only_the_number_is_replaced():
    assert hide("9876543210 do pizza bhejo") == ("[PHONE] do pizza bhejo", 1)
    assert hide("order from 9876543210") == ("order from [PHONE]", 1)
    text = "order id ORD-101, phone 9876543210, a@b.in"
    assert hide(text) == ("order id ORD-101, phone [PHONE], [EMAIL]", 2)


def test_tool_arguments_stay_valid_json():
    given = {"phone": 9876543210, "order_id": "ORD-101", "id": "a@b.in", "n": 2, "new": True}
    call = {"id": "call_9876543210", "extra_content": {"google": {"thought_signature": "9876543210"}}}
    call["function"] = {"name": "refund", "arguments": json.dumps(given)}
    body, count = hide_request({"messages": [{"role": "assistant", "tool_calls": [call]}]})
    after = body["messages"][0]["tool_calls"][0]
    assert json.loads(after["function"]["arguments"]) == {
        "phone": "[PHONE]", "order_id": "ORD-101", "id": "[EMAIL]", "n": 2, "new": True
    }
    assert count == 2
    assert after["id"] == call["id"] and after["extra_content"] == call["extra_content"]


def test_hindi_written_as_codes_in_json_is_hidden():
    text = json.dumps({"p": "९८७६५४३२१०", "w": "नौ आठ सात छह पांच चार तीन दो एक शून्य"})
    assert "\\u" in text
    assert hide(text) == ('{"p": "[PHONE]", "w": "[PHONE]"}', 2)


def test_nothing_private_reaches_the_ai_or_the_log(gateway, caplog):
    caplog.set_level(logging.INFO)
    ais = FakeAIs(big=lambda: httpx.Response(500))
    gateway.app.state.http = ais.http()
    call = {"id": "c1", "type": "function"}
    call["function"] = {"name": "find", "arguments": '{"mail": "a@b.in"}'}
    body = {
        "model": "auto",
        "user": "a@b.in",
        "metadata": {"phone": "9876543210"},
        "messages": [
            {"role": "system", "content": "Helpline 9876543210"},
            {"role": "user", "content": [{"type": "text", "text": "PAN ABCDE1234F"}]},
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "c1", "content": '{"aadhaar": "1234 5678 9012"}'},
            {"role": "user", "content": "nau aath saat chhe paanch char teen do ek shunya"},
        ],
    }
    r = gateway.post(PATH, json=body, headers=team_headers())
    assert r.status_code == 200 and r.headers["x-tomato-hidden"] == "7"
    assert len(ais.requests) == 3
    for seen in (json.dumps(ais.requests), caplog.text):
        for secret in ("9876543210", "a@b.in", "ABCDE1234F", "5678", "nau aath"):
            assert secret not in seen
    assert "hidden=7" in caplog.text


def test_header_is_zero_when_nothing_is_hidden(gateway):
    gateway.app.state.http = FakeAIs().http()
    body = {"messages": [{"role": "user", "content": "do pizza"}]}
    assert gateway.post(PATH, json=body, headers=team_headers()).headers["x-tomato-hidden"] == "0"
    assert gateway.post(PATH, json=body).headers["x-tomato-hidden"] == "0"
