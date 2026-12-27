import asyncio
import json
import time

import httpx
import pytest

from gateway.cache import WholeAnswer, find_difference, group_key, is_yes, plain_question
from scripts.cache_pairs import SAME, TRICKY
from shared.settings import settings
from tests.fakes import FakeAIs, Site, answer, piece, stream, team_headers, usage

PATH = "/v1/chat/completions"
VECTOR = settings.vector_model
JUDGE = settings.groq_small_model


def fake_vector(*start):
    return [*start, *[0.0] * (768 - len(start))]


class CacheAIs(FakeAIs):
    """Also makes fake vectors. Unknown questions all get the same one, so they look alike."""

    def __init__(self, vectors=None, vector_reply=None, **by_name):
        super().__init__(**by_name)
        self.vectors, self.vector_reply, self.asked = vectors or {}, vector_reply, []

    async def __call__(self, request):
        if not request.url.path.endswith(":embedContent"):
            self.asked.append(json.loads(request.content)["model"])
            return await super().__call__(request)
        self.asked.append(VECTOR)
        if self.vector_reply is not None:
            await asyncio.sleep(0)
            reply = self.vector_reply
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, float):
                await asyncio.sleep(reply)
                return httpx.Response(500)
            return reply
        text = json.loads(request.content)["content"]["parts"][0]["text"]
        question = text.partition("query: ")[2]
        values = self.vectors.get(question, fake_vector(1.0))
        return httpx.Response(
            200, json={"embedding": {"values": values}, "usageMetadata": {"promptTokenCount": 7}}
        )


class CacheSite(Site):
    def send(self, question="How do I pay?", headers=None, ais=None, extra=None, **body):
        self.ais = ais or CacheAIs(small=answer("yes", usage(20, 1)), big=answer("saved answer"))
        self.state.http = self.ais.http()
        messages = body.pop("messages", [{"role": "user", "content": question}])
        r = self.gateway.post(
            PATH, json={"model": "auto", "messages": messages, **body},
            headers={**(headers or self.team), **(extra or {})},
        )
        self.wait_for_saving()
        return r

    def wait_for_saving(self):
        async def wait():
            if self.state.cache.tasks:
                await asyncio.wait(self.state.cache.tasks)

        self.gateway.portal.call(wait)

    def sql(self, text, *values):
        return self.gateway.portal.call(self.state.db.fetch, text, *values)


@pytest.fixture
def site(own_database, gateway, monkeypatch):
    monkeypatch.setattr(settings, "cache", True)
    monkeypatch.setattr(settings, "team_memory_seconds", 0)
    site = CacheSite(gateway)
    site.team = team_headers()
    return site


def word(r):
    assert r.status_code == 200, r.text
    return r.headers["x-tomato-cache"]


def text(r):
    return r.json()["choices"][0]["message"]["content"]


def test_the_same_words_need_no_ai(site):
    first = site.send()
    assert word(first) == "miss" and text(first) == "saved answer"
    again = site.send("  How do   I pay? ", ais=CacheAIs(big=answer("new answer")))
    assert word(again) == "hit" and text(again) == "saved answer"
    assert site.ais.asked == []
    assert again.json()["usage"]["total_tokens"] == 0
    assert float(again.headers["x-tomato-cost-inr"]) == 0
    assert again.headers["x-tomato-model"] == settings.groq_model
    assert again.json()["model"] == settings.groq_model


def test_a_similar_question_costs_only_the_checks(site):
    site.send()
    r = site.send("How can I pay?")
    assert word(r) == "hit" and text(r) == "saved answer"
    assert site.ais.asked == [VECTOR, JUDGE]
    assert r.json()["usage"] == {"prompt_tokens": 27, "completion_tokens": 1, "total_tokens": 28}
    trace = site.last()
    assert trace["cache_hit"] is True and trace["provider"] is None and trace["fallback"] is None
    assert (trace["input_tokens"], trace["output_tokens"]) == (27, 1)
    assert [t["purpose"] for t in trace["tries"]] == ["cache vector", "cache check"]
    assert trace["tries"][0]["score"] == 1 and trace["answer"] == "saved answer"
    assert trace["cost_inr"] == pytest.approx(float(r.headers["x-tomato-cost-inr"]))
    # A hit is not saved again, so small differences cannot add up.
    assert len(site.sql("SELECT 1 FROM cached_answers")) == 1


def test_one_team_never_gets_the_answer_of_another(site):
    other = team_headers()
    assert word(site.send()) == "miss"
    for question in ("How do I pay?", "How can I pay?"):
        ais = CacheAIs(big=answer("answer for the other team"), small=answer("yes"))
        r = site.send(question, headers=other, ais=ais)
        assert text(r) == "answer for the other team"
        assert settings.groq_model in site.ais.asked or question == "How can I pay?"
    # The rows of both teams exist, and each team reads its own.
    assert text(site.send(headers=other)) == "answer for the other team"
    assert text(site.send()) == "saved answer"
    rows = site.sql("SELECT team_id, count(*) FROM cached_answers GROUP BY 1")
    assert [row["count"] for row in rows] == [1, 1]


def test_a_team_is_not_even_compared_with_another(site):
    site.send()
    site.send("How can I pay?", headers=team_headers())
    assert JUDGE not in site.ais.asked
    assert site.last()["tries"][0]["result"] == "no saved question to compare"


@pytest.mark.parametrize(
    "old, new",
    [
        ("What is the refund for 500 rupees?", "What is the refund for 5000 rupees?"),
        ("Do I get a refund if it came?", "Do I get a refund if it did not come?"),
        ("When will it arrive?", "Where will it arrive?"),
        ("Status of ORD-102?", "Status of ORD-103?"),
    ],
)
def test_the_word_rules_win_over_the_judge(site, old, new):
    site.send(old)
    r = site.send(new, ais=CacheAIs(small=answer("yes"), big=answer("other answer")))
    assert word(r) == "miss" and text(r) == "other answer"
    assert site.ais.asked == [VECTOR, settings.groq_model]


def test_word_rules():
    same = [
        ("refund for ₹5,000", "refund for 5000 rupees"),
        ("५०० रुपये का रिफंड", "500 रुपये का रिफंड"),
        ("I don't want it", "I do not want it"),
        ("मुझे रिफंड कैसे मिलेगा?", "Mujhe refund kaise milega?"),
        ("कब आएगा", "kab aayega"),
    ]
    different = [
        ("5 to 10 days", "10 to 5 days"), ("price 5.50", "price 550"), ("ORD-1", "ORD-2"),
        ("two pizzas", "three pizzas"), ("kab aayega", "kahan aayega"), ("mila", "nahi mila"),
        ("रिफंड मिला", "रिफंड नहीं मिला"), ("why", "how"),
    ]
    assert [find_difference(a, b) for a, b in same] == [None] * len(same)
    assert all(find_difference(a, b) for a, b in different)
    # "The food was cold when it came" is refused for its "when". That is a safe miss.
    refused = [new for old, _, new in SAME if find_difference(old, new)]
    assert refused == ["The food was cold when it came. What are my options?"]
    assert [bool(find_difference(old, new)) for old, _, new in TRICKY] == (
        [True, False, True, True, True, False, False, False, False, False]
    )


@pytest.mark.parametrize(
    "said", ["no", "No, it does not.", "maybe", "yes, but only partly", "", "yes no", "yesterday"]
)
def test_only_a_clear_yes_is_a_hit(site, said):
    site.send()
    r = site.send("How can I pay?", ais=CacheAIs(small=answer(said), big=answer("new")))
    assert word(r) == "miss" and text(r) == "new"


def test_a_clear_yes():
    for said in ("yes", "Yes.", " YES\n", '"yes"'):
        assert is_yes(answer(said).json())


def test_streams_get_and_fill_saved_answers(site):
    pieces = [piece("saved "), piece("answer"), piece("", "stop")]
    r = site.send(stream=True, ais=CacheAIs(big=stream(*pieces)))
    assert word(r) == "miss"
    assert word(site.send()) == "hit" and text(site.send()) == "saved answer"
    r = site.send(stream=True, stream_options={"include_usage": True})
    assert word(r) == "hit" and r.headers["content-type"].startswith("text/event-stream")
    events = [e[6:] for e in r.text.strip().split("\n\n")]
    assert events.pop() == "[DONE]"
    data = [json.loads(e) for e in events]
    said = "".join(c["delta"].get("content") or "" for d in data for c in d["choices"])
    assert said == "saved answer"
    assert data[-1]["usage"]["total_tokens"] == 0


@pytest.mark.parametrize(
    "reply",
    [
        answer("cut off").json() | {"choices": [
            {"message": {"content": "cut"}, "finish_reason": "length"}]},
        answer("Call 9876543210").json(),
        answer("x" * 4001).json(),
        answer("", tool_calls=[{"id": "1"}]).json(),
    ],
)
def test_these_answers_are_not_saved(reply):
    whole = WholeAnswer()
    whole.add(reply)
    assert not whole.may_be_saved


def test_a_broken_stream_is_not_saved(site):
    site.send(stream=True, ais=CacheAIs(big=stream(piece("half"), httpx.ReadError("gone"))))
    assert site.sql("SELECT 1 FROM cached_answers") == []


HELLO = {"role": "user", "content": "How do I pay?"}
TOOL = {"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}


@pytest.mark.parametrize(
    "body, extra",
    [
        ({"tools": [TOOL]}, {}),
        ({"messages": [HELLO, {"role": "assistant", "content": "x"}, HELLO]}, {}),
        ({"messages": [HELLO, HELLO]}, {}),
        ({"question": "My number is 9876543210. How do I pay?"}, {}),
        ({"response_format": {"type": "json_object"}}, {}),
        ({"fallback": False}, {}),
        ({"n": 2}, {}),
        ({}, {"X-Tomato-Chaos": "fail-provider=gemini"}),
    ],
)
def test_the_cache_is_never_used_for(site, body, extra):
    for _ in range(2):
        ais = CacheAIs(big=answer("{}"))
        assert word(site.send(ais=ais, extra=extra, **body)) == "skipped"
        assert site.ais.asked == [settings.groq_model]
    assert site.sql("SELECT 1 FROM cached_answers") == []
    assert site.last()["cache_hit"] is None


def test_everything_that_changes_an_answer_makes_another_group():
    body = {"model": "auto", "messages": [{"role": "system", "content": "Be kind"}, HELLO]}
    models = ["known-model"]

    def key(policy="cheapest", prompt=("p", 1), blocked=(), **changes):
        return group_key({**body, **changes}, policy, models, list(prompt), list(blocked))

    others = [
        key(policy="fastest"), key(prompt=("p", 2)), key(blocked=["politics"]),
        key(temperature=0), key(max_tokens=5), key(model="known-model"),
        key(messages=[{"role": "system", "content": "Be rude"}, HELLO]),
        key(messages=[HELLO]),
    ]
    assert len({key(), *others}) == len(others) + 1
    assert key() == key(model="gpt-4") == key(stream=True) == key(temperature=None)


def test_groups_are_separate_in_real_requests(site):
    site.send()
    for body in ({"temperature": 0}, {"model": "cheapest"}, {"model": settings.gemini_model},
                 {"messages": [{"role": "system", "content": "Be rude"}, HELLO]}):
        ais = CacheAIs(small=answer("yes"))
        assert word(site.send(ais=ais, **body)) == "miss", body


def test_the_live_prompt_version_separates_answers(site):
    prompt = {"name": "refund-agent"}
    site.send(prompt=prompt)
    assert word(site.send(prompt=prompt)) == "hit"
    site.sql("UPDATE prompt_labels SET version = 1 WHERE name = 'refund-agent'")
    site.state.prompts.saved.clear()
    assert word(site.send(prompt=prompt)) == "miss"


def test_settings_of_a_team(site):
    site.send()
    vectors = {"How can I pay?": fake_vector(0.8, 0.6)}

    def ask():
        ais = CacheAIs(vectors, small=answer("yes"), big=answer("new"))
        site.sql("DELETE FROM cached_answers WHERE question = 'How can I pay?'")
        return word(site.send("How can I pay?", ais=ais))

    site.sql("UPDATE teams SET cache_cutoff = 0.81")
    assert ask() == "miss" and site.ais.asked == [VECTOR, settings.groq_model]
    site.sql("UPDATE teams SET cache_cutoff = 0.79")
    assert ask() == "hit"
    site.sql("UPDATE teams SET cache_on = false")
    assert ask() == "skipped" and word(site.send()) == "skipped"
    site.sql("UPDATE teams SET cache_on = true, cache_ttl_hours = 2")
    site.sql("UPDATE cached_answers SET created_at = now() - interval '119 minutes'")
    assert word(site.send()) == "hit"
    site.sql("UPDATE cached_answers SET created_at = now() - interval '121 minutes'")
    assert word(site.send()) == "miss"
    # The new answer replaced the old one, and starts a new time.
    assert word(site.send()) == "hit"


def test_the_main_switch(site, monkeypatch):
    site.send()
    monkeypatch.setattr(settings, "cache", False)
    assert word(site.send()) == "skipped"


@pytest.mark.parametrize(
    "vector_reply",
    [
        httpx.ConnectError("gone"), httpx.Response(429), httpx.Response(200, text="?"),
        httpx.Response(200, json={}), httpx.Response(200, json={"embedding": {"values": [1]}}),
        httpx.Response(200, json=[1]),
    ],
)
def test_a_broken_vector_model_changes_nothing(site, vector_reply):
    ais = CacheAIs(vector_reply=vector_reply, big=answer("still works"))
    r = site.send(ais=ais)
    assert word(r) == "miss" and text(r) == "still works"
    assert site.last()["tries"][0]["error"]
    # Without a vector, the same words are still found.
    assert word(site.send()) == "hit"


def test_a_slow_vector_model_or_judge_is_left_behind(site, monkeypatch):
    monkeypatch.setattr(settings, "cache_seconds", 0.4)
    monkeypatch.setattr(settings, "vector_seconds", 0.3)
    start = time.perf_counter()
    r = site.send(ais=CacheAIs(vector_reply=5.0, big=answer("saved answer")))
    assert text(r) == "saved answer" and time.perf_counter() - start < 2
    assert site.last()["tries"][0]["error"] == "took too long"

    async def slow():
        await asyncio.sleep(5)
        return answer("yes")

    site.send("How may I pay?")  # saves a question with a vector
    start = time.perf_counter()
    r = site.send("How can I pay?", ais=CacheAIs(small=slow, big=answer("new")))
    assert word(r) == "miss" and text(r) == "new" and time.perf_counter() - start < 2
    assert site.last()["tries"][1]["error"] == "too slow for the cache"


def test_a_vector_model_that_keeps_failing_gets_a_rest(site):
    for number in range(4):
        ais = CacheAIs(vector_reply=httpx.Response(500))
        site.send(f"question {number}", ais=ais)
    assert site.ais.asked == [settings.groq_model]


def test_a_broken_table_changes_nothing(site):
    site.sql("DROP TABLE cached_answers")
    for _ in range(2):
        r = site.send()
        assert word(r) == "miss" and text(r) == "saved answer"


def test_a_blocked_topic_is_checked_before_similar_answers(site):
    site.team = team_headers(limits={"blocked_topics": ["politics"]})
    ais = CacheAIs(small=answer("no"), big=answer("saved answer"))
    site.send(ais=ais)
    assert site.ais.asked == [JUDGE, VECTOR, settings.groq_model]
    assert word(site.send()) == "hit" and site.ais.asked == []
    # The new wording is refused, although a similar answer is saved.
    r = site.send("How can I pay?", ais=CacheAIs(small=answer("yes")))
    assert r.json()["error"]["code"] == "blocked_topic" and site.ais.asked == [JUDGE]


def test_an_unchecked_question_is_not_saved(site):
    site.team = team_headers(limits={"blocked_topics": ["politics"]})
    ais = CacheAIs(small=answer("hmm"), gemini=answer("hmm"), big=answer("ok"))
    assert text(site.send(ais=ais)) == "ok"
    assert site.sql("SELECT 1 FROM cached_answers") == []


def test_hits_count_for_the_rate_limit_but_not_for_the_budget(site):
    site.team = team_headers(limits={"rpm": 3})
    site.send()
    [before] = site.get("/api/teams").json()["teams"][:1]
    assert word(site.send()) == word(site.send()) == "hit"
    assert site.send().json()["error"]["code"] == "rate_limit_exceeded"
    assert before["cache_on"] is True


def test_the_hit_rate(site):
    site.send()
    site.send()
    site.send()
    site.send(fallback=False)
    site.save()
    # 2 hits of 3 lookups. The skipped request does not count.
    assert site.get("/api/summary").json()["cache_hit_rate"] == 0.6667


def test_settings_through_the_teams_path(site, monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "pw")
    admin = {"X-Admin-Password": "pw"}
    body = {"name": "x", "cache_on": False, "cache_cutoff": 0.9, "cache_ttl_hours": 5}
    made = site.gateway.post("/api/teams", json=body, headers=admin).json()
    team = site.get("/api/teams").json()["teams"][0]
    assert {k: team[k] for k in body} == body
    path = f"/api/teams/{made['id']}"
    r = site.gateway.patch(path, json={"cache_ttl_hours": 6}, headers=admin).json()
    assert (r["cache_on"], r["cache_cutoff"], r["cache_ttl_hours"]) == (False, 0.9, 6)
    for wrong in ({"cache_on": 1}, {"cache_cutoff": 1.1}, {"cache_cutoff": None},
                  {"cache_ttl_hours": 0}, {"cache_ttl_hours": 721}, {"cache_ttl_hours": 1.5}):
        assert site.gateway.patch(path, json=wrong, headers=admin).status_code == 400, wrong


def test_plain_question():
    def read(*messages, **body):
        return plain_question({"messages": list(messages), **body})

    system = {"role": "system", "content": "s"}
    assert read(system, HELLO) == read(HELLO) == "How do I pay?"
    assert read(system) is None and read(HELLO, system) is None
    assert read({"role": "user", "content": [{"type": "text", "text": "x"}]}) is None
    assert read({"role": "user", "content": "x" * 2001}) is None
    assert read({"role": "user", "content": " "}) is None


def test_the_usual_cutoff_is_the_one_that_was_measured(site):
    from scripts import score_cache

    rows = json.loads(score_cache.FILE.read_text(encoding="utf-8"))
    [team] = site.sql("SELECT cache_cutoff FROM teams LIMIT 1")
    assert team["cache_cutoff"] == score_cache.choose(rows)
    count, right = score_cache.served(rows, team["cache_cutoff"])
    assert count == right > 0
