# Tomato AI Platform

An OpenAI-compatible gateway for Tomato's product teams, and a refund agent that uses it.

**Status:** step 8. The gateway picks an AI by team policy, streams answers, supports tools, switches AI when one fails, and enforces rate limits and monthly budgets. It hides private details, refuses blocked topics and checks JSON answers. It saves a trace of every request. A refund agent runs through it. Prompts have versions, and an eval compares two versions on two models.

## Run it (Windows)
1. Copy `.env.example` to `.env` and fill in the keys and model names.
2. `docker compose up -d`
3. `python -m venv .venv`
4. `.venv\Scripts\python -m pip install -r requirements.txt`
5. `.venv\Scripts\python -m scripts.migrate` (creates the tables; run it again after a new file in `db/`)
6. `.venv\Scripts\python -m scripts.create_team my-team` (prints the team key once). Add `cheapest` or `fastest` after the name to change the policy. Limits are optional: `--rpm 60 --token-budget 100000 --budget-inr 50`.
7. `.venv\Scripts\python -m uvicorn gateway.main:app --port 8000`
8. In a second window: `.venv\Scripts\python -m worker.main` (saves the traces every 15 seconds)

Screens: open http://127.0.0.1:8000/ for the Dashboard. The menu leads to the Refund agent, Traces, Prompts and evals, Playground and Teams. They need no login. Changes ask for `ADMIN_PASSWORD`. Without the worker, no new traces appear.

Numbers and traces: `/api/summary`, `/api/traces` and `/api/traces/<trace id>`. They need no key, so anyone who can open the gateway can read them.

To put it online, see `docs/DEPLOY.md`.

Tests, with fake AIs: `.venv\Scripts\python -m pytest -q`. Tests use a pretend AI, to save money and to create failures. The running app uses real AIs.

Real checks, use quota and need a running gateway: `.venv\Scripts\python -m scripts.check_gateway`, `.venv\Scripts\python -m scripts.check_limits`, `.venv\Scripts\python -m scripts.check_guardrails` and, with the worker running too, `.venv\Scripts\python -m scripts.check_traces`

Refund agent, with the gateway running: `POST /api/refund/chat` with `{"message": "ORD-102 came late, I want a refund"}`. The sample orders are ORD-101 to ORD-112. Real check, uses quota and needs the worker too: `.venv\Scripts\python -m scripts.check_refunds`

Prompts, evals and teams: `/api/prompts`, `/api/evals/runs` and `/api/teams`. Anyone can read them. Changes need the header `X-Admin-Password`, which must match `ADMIN_PASSWORD` in `.env`.

Small real eval, 2 cases and 8 AI calls, needs the worker too: `.venv\Scripts\python -m scripts.check_evals`

Screens ask questions at `/api/demo/chat/completions`, which works like `/v1/chat/completions` but needs no key. It uses the shared team `demo` (30 requests a minute, 20 rupees a month).

Cache: a repeated question is answered from memory, for the same team only. The header `X-Tomato-Cache` says `hit`, `miss` or `skipped`. The cutoff 0.94 was chosen from 20 labelled pairs: 9 answers were served and 9 were right. The same pairs chose the cutoff, and 20 are few, so this is a first measure and not a promise. `python -m scripts.score_cache --show` prints every pair without using quota. Real check, uses quota and needs the worker too: `.venv\Scripts\python -m scripts.check_cache`

Our own time per request, with a fake AI: `.venv\Scripts\python -m scripts.measure_overhead`

Test addresses `/api/eval/team` and `/api/eval/providers`: set `EVAL_HOOKS=true` in `.env`. They have no password, so anyone who finds them can create a team.

## Known limits
- Teams made at `/api/eval/team` with `budget_inr` have the cache switched off, so that a budget test measures real spending. Without `budget_inr`, the cache is on. The answer of that address does not say which one it is, but the header `X-Tomato-Cache` does: `skipped` means the cache was not used.
- All other teams start with the cache on, also when they have a budget. A question answered from memory with the same words costs 0 rupees. It still counts for requests per minute.
