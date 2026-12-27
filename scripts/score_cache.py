"""Chooses the cutoff of the cache from 20 pairs. Uses quota: 40 vectors and up to 20 AI checks.

The numbers are saved in docs/cache_scores.json. With --show, only that file is read.
"""

import asyncio
import json
import sys
from collections import defaultdict
from pathlib import Path

import httpx

from gateway.breaker import Breaker
from gateway.cache import ask_vector, find_difference, is_yes, judge_request
from gateway.calls import Call
from gateway.errors import GatewayError
from gateway.providers import ready_providers
from gateway.routing import Times
from scripts.cache_pairs import PAIRS
from shared.settings import settings

FILE = Path(__file__).parent.parent / "docs" / "cache_scores.json"
# Groq allows 10 a minute.
JUDGE_PAUSE = 7
CUTOFFS = [n / 100 for n in range(50, 100)]


async def judge(http, provider, old: str, answer: str, new: str) -> str:
    call = Call(http, defaultdict(Breaker), Times(), judge_request(old, answer, new))
    try:
        reply = (await call.run([provider], may_retry=False)).reply
        return "yes" if is_yes(reply) else "no"
    except GatewayError:
        return f"error: {call.last_failure.reason if call.last_failure else 'refused'}"


async def measure() -> list[dict]:
    gemini = next(p for p in ready_providers() if p.name == "gemini")
    small = next(p for p in ready_providers() if p.model == settings.groq_small_model)
    rows = []
    async with httpx.AsyncClient(timeout=20) as http:
        for old, answer, new, same in PAIRS:
            vectors, tokens = [], 0
            for question in (old, new):
                vector, usage = await ask_vector(http, gemini, question)
                vectors.append(vector)
                tokens += usage.input_tokens
            # Both vectors have length 1, so this sum is the similarity.
            score = sum(a * b for a, b in zip(*vectors))
            lengths = [round(sum(a * a for a in v), 4) for v in vectors]
            rule = find_difference(old, new)
            said = None
            if not rule:
                said = await judge(http, small, old, answer, new)
                await asyncio.sleep(JUDGE_PAUSE)
            rows.append({"old": old, "new": new, "same": same, "score": round(score, 4),
                         "rule": rule, "judge": said, "tokens": tokens, "lengths": lengths})
            print(f"{len(rows)} of {len(PAIRS)}", flush=True)
            # Saved after each pair, so a refused call does not lose the paid ones.
            FILE.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return rows


def served(rows: list[dict], cutoff: float, with_judge: bool = True) -> tuple[int, int]:
    """Returns how many answers are served, and how many of those are right."""
    hits = [
        r for r in rows
        if r["score"] >= cutoff and not r["rule"] and (not with_judge or r["judge"] == "yes")
    ]
    return len(hits), sum(r["same"] for r in hits)


def choose(rows: list[dict]) -> float:
    """First no wrong answer, then the most right ones, then the highest cutoff."""
    def value(cutoff):
        count, right = served(rows, cutoff)
        return right - count, right, cutoff
    return max(CUTOFFS, key=value)


def show(rows: list[dict]) -> None:
    for r in rows:
        kind = "same  " if r["same"] else "tricky"
        print(f"{kind} {r['score']:.4f}  judge: {r['judge'] or '-':<4} {r['rule'] or ''}")
        print(f"       {r['old']}  |  {r['new']}")
    best = choose(rows)
    print("\ncutoff   served, right with the judge   served, right without the judge")
    for cutoff in sorted({0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, best}):
        a, b = served(rows, cutoff), served(rows, cutoff, with_judge=False)
        print(f"{cutoff:.2f}     {a[0]:>3}, {a[1]:>3}{'':<24}{b[0]:>3}, {b[1]:>3}"
              f"{'   <- chosen' if cutoff == best else ''}")
    print(f"AI checks without an answer: {sum(str(r['judge']).startswith('error') for r in rows)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if "--show" in sys.argv:
        show(json.loads(FILE.read_text(encoding="utf-8")))
    else:
        show(asyncio.run(measure()))
