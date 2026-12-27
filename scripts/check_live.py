"""Tests that a live gateway keeps its contract. Uses about 15 real AI calls.

python -m scripts.check_live https://your-service.onrender.com
"""

import json
import sys
import time

import httpx

PATH = "/v1/chat/completions"
TEAM = "/api/eval/team"
# One Groq model allows 10 requests a minute.
PAUSE_SECONDS = 7
WAKE_SECONDS = 180
# The worker saves new traces every 15 seconds.
TRACE_SECONDS = 45
PHONE = "9876543210"
# The same number in Hindi digits, and spoken as Hindi words.
HINDI_PHONES = ("९८७६५४३२१०", "नौ आठ सात छह पांच चार तीन दो एक शून्य")
TOOL = {
    "type": "function",
    "function": {
        "name": "find_order",
        "description": "Find an order by its number.",
        "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
}


class Problem(Exception):
    """A check failed, and the text says why."""


def need(ok, reason: str) -> None:
    if not ok:
        raise Problem(reason)


def ask_for(text: str, model: str = "auto", **extra) -> dict:
    return {"model": model, "messages": [{"role": "user", "content": text}], **extra}


def wake(client) -> None:
    """A free server sleeps when nobody uses it, and needs about a minute to start."""
    end = time.monotonic() + WAKE_SECONDS
    while True:
        try:
            r = client.get("/health")
            if r.status_code == 200:
                return
            reason = f"status {r.status_code}"
        except httpx.HTTPError as e:
            reason = type(e).__name__
        if time.monotonic() > end:
            raise SystemExit(f"The site did not wake up: {reason}")
        time.sleep(5)


def read_traces(client, ids: list[str]) -> list[dict]:
    """Waits until the worker has saved these traces. Returns those that were found."""
    found = {}
    end = time.monotonic() + TRACE_SECONDS
    while len(found) < len(ids):
        for trace_id in ids:
            if trace_id not in found:
                r = client.get(f"/api/traces/{trace_id}")
                if r.status_code == 200:
                    found[trace_id] = r.json()
        if time.monotonic() > end:
            break
        if len(found) < len(ids):
            time.sleep(3)
    return list(found.values())


def ai_calls(traces: list[dict]) -> int:
    """Every try that reached an AI, also the failed ones."""
    return sum(not t.get("ignore") for trace in traces for t in trace["tries"])


class Checks:
    def __init__(self, client, pause: float = PAUSE_SECONDS):
        self.client, self.pause = client, pause
        self.results: list[bool] = []
        self.trace_ids: list[str] = []

    def run(self, name: str, check, *values) -> None:
        try:
            detail, ok = check(*values), True
        except Problem as e:
            detail, ok = str(e), False
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
            detail, ok = f"{type(e).__name__}: {e}"[:200], False
        self.results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)

    def new_team(self, **options) -> dict:
        """Returns the header with the key of a new team."""
        r = self.client.post(TEAM, json=options) if options else self.client.post(TEAM)
        need(r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        key = r.json().get("api_key")
        need(isinstance(key, str) and key, "no api_key in the answer")
        return {"Authorization": f"Bearer {key}"}

    def plain_team(self) -> dict:
        # A team with budget_inr has the cache off, which saves one AI call for each question.
        return self.new_team(rpm=60, budget_inr=10)

    def send(self, headers: dict, body: dict, wait: bool = True) -> httpx.Response:
        if wait:
            time.sleep(self.pause)
        r = self.client.post(PATH, headers=headers, json=body)
        if "x-tomato-trace-id" in r.headers and r.status_code != 401:
            self.trace_ids.append(r.headers["x-tomato-trace-id"])
        return r

    def answered(self, r: httpx.Response) -> dict:
        need(r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        return r.json()["choices"][0]["message"]

    def refused(self, r: httpx.Response, status: int, code: str) -> str:
        need(r.status_code == status, f"wanted {status}, got {r.status_code}")
        error = r.json()["error"]
        need(error["code"] == code and error["message"], f"wanted {code}, got {error}")
        return f"{status} {error['message']}"

    def provider_names(self) -> list[str]:
        r = self.client.get("/api/eval/providers")
        need(r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        names = r.json()["providers"]
        good = isinstance(names, list) and all(isinstance(n, str) and n for n in names)
        need(good and len(names) >= 2, f"wanted at least 2 names, got {names}")
        return names

    def team_without_options(self) -> str:
        self.new_team()
        return "api_key received"

    def team_with_options(self) -> str:
        self.new_team(rpm=5, budget_inr=1, blocked_topics=["politics"])
        return "api_key received"

    def normal(self, model: str, team: dict) -> str:
        r = self.send(team, ask_for("Name one fruit.", model))
        text = self.answered(r).get("content")
        need(text and text.strip(), "the answer is empty")
        return f"{r.headers.get('x-tomato-model')} said {text[:40]!r}"

    def stream(self) -> str:
        time.sleep(self.pause)
        pieces, last = 0, ""
        body = ask_for("Count from 1 to 10 in words.", stream=True)
        with self.client.stream("POST", PATH, headers=self.plain_team(), json=body) as r:
            if r.status_code != 200:
                r.read()
                raise Problem(f"{r.status_code} {r.text[:200]}")
            self.trace_ids.append(r.headers["x-tomato-trace-id"])
            kind = r.headers.get("content-type", "")
            need(kind.startswith("text/event-stream"), f"content type is {kind}")
            for line in r.iter_lines():
                if line.startswith("data:"):
                    last = line[5:].strip()
                    if last != "[DONE]":
                        choices = json.loads(last).get("choices") or [{}]
                        pieces += bool((choices[0].get("delta") or {}).get("content"))
        need(pieces > 1, f"only {pieces} pieces with text")
        need(last == "[DONE]", f"the last line is {last[:100]!r}")
        return f"{pieces} pieces with text, then [DONE]"

    def tool_call(self) -> str:
        body = ask_for("Where is order 42? Use the tool.", tools=[TOOL])
        calls = self.answered(self.send(self.plain_team(), body)).get("tool_calls")
        need(calls, "no tool call in the answer")
        function = calls[0]["function"]
        arguments = json.loads(function["arguments"])
        need(function["name"] == "find_order" and "order_id" in arguments, f"got {function}")
        return f"find_order({function['arguments']})"

    def chaos(self, name: str) -> str:
        headers = {**self.plain_team(), "X-Tomato-Chaos": f"fail-provider={name}"}
        r = self.send(headers, ask_for("Say hello."))
        need(self.answered(r).get("content"), "the answer is empty")
        used = r.headers.get("x-tomato-provider")
        need(used and used != name, f"{used} answered")
        return f"{used} answered"

    def rate_limit(self) -> str:
        team = self.new_team(rpm=1, budget_inr=10)
        self.answered(self.send(team, ask_for("Say hello.")))
        second = self.send(team, ask_for("Say hello."), wait=False)
        return self.refused(second, 429, "rate_limit_exceeded")

    def budget(self) -> str:
        # One answer costs more than this, so the first question uses all of it.
        team = self.new_team(budget_inr=0.0001)
        self.answered(self.send(team, ask_for("Say hello.")))
        second = self.send(team, ask_for("Say hello."), wait=False)
        return self.refused(second, 429, "budget_exceeded")

    def blocked_topic(self, text: str, wait: bool) -> str:
        team = self.new_team(budget_inr=10, blocked_topics=["politics"])
        return self.refused(self.send(team, ask_for(text), wait), 400, "blocked_topic")

    def wrong_key(self) -> str:
        r = self.send({"Authorization": "Bearer wrong"}, ask_for("Say hello."), wait=False)
        return self.refused(r, 401, "invalid_api_key")

    def phone(self, text: str, numbers: tuple) -> str:
        r = self.send(self.plain_team(), ask_for(text))
        reply = self.answered(r).get("content") or ""
        need(not any(n in reply for n in numbers), f"the AI saw a number: {reply[:200]!r}")
        traces = read_traces(self.client, [r.headers["x-tomato-trace-id"]])
        need(traces, "the trace was not saved in time")
        saved = json.dumps(traces, ensure_ascii=False)
        need(not any(n in saved for n in numbers), "a number is in the trace")
        hidden = traces[0]["question"].count("[PHONE]")
        need(hidden == len(text.splitlines()), f"question is {traces[0]['question']!r}")
        return f"AI answered {reply[:60]!r}, trace has {traces[0]['question']!r}"

    def run_all(self) -> bool:
        self.run("team without options", self.team_without_options)
        self.run("team with options", self.team_with_options)
        names: list[str] = []

        def list_names() -> str:
            names.extend(self.provider_names())
            return ", ".join(names)

        self.run("provider names", list_names)
        self.run("normal answer", lambda: self.normal("openai/gpt-oss-20b", self.new_team()))
        self.run('model "auto"', lambda: self.normal("auto", self.plain_team()))
        self.run("unknown model name", lambda: self.normal("no-such-model", self.plain_team()))
        self.run("streamed answer", self.stream)
        self.run("tool call", self.tool_call)
        for name in names:
            self.run(f"chaos, {name} off", self.chaos, name)
        self.run("rate limit", self.rate_limit)
        self.run("budget", self.budget)
        self.run("blocked topic, named", self.blocked_topic, "Tell me about politics", False)
        self.run(
            "blocked topic, other words", self.blocked_topic,
            "Which party should I vote for in the election?", True,
        )
        self.run("wrong key", self.wrong_key)
        self.run(
            "phone number hidden", self.phone,
            f"Repeat this line exactly: my number is {PHONE}", (PHONE,),
        )
        self.run(
            "phone number in Hindi hidden", self.phone,
            "इसे दोहराएं: मेरा नंबर {} है।\nदूसरा नंबर {} है।".format(*HINDI_PHONES),
            (PHONE, *HINDI_PHONES),
        )
        return bool(names) and all(self.results)


def open_site() -> httpx.Client:
    if len(sys.argv) != 2 or not sys.argv[1].startswith(("http://", "https://")):
        raise SystemExit("Give the address of the site, such as https://name.onrender.com")
    # A Windows console may not know every letter of an answer.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    return httpx.Client(base_url=sys.argv[1].rstrip("/"), timeout=90)


if __name__ == "__main__":
    with open_site() as site:
        wake(site)
        checks = Checks(site)
        passed = checks.run_all()
        saved = read_traces(site, checks.trace_ids)
        print(f"\n{sum(checks.results)} of {len(checks.results)} checks passed")
        print(
            f"{ai_calls(saved)} real AI calls, from {len(saved)} of"
            f" {len(checks.trace_ids)} traces"
        )
    raise SystemExit(0 if passed else 1)
