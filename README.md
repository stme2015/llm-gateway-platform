# Tomato AI Platform

An OpenAI-compatible gateway for Tomato's product teams, and a refund agent that uses it.

**Status:** step 4. The gateway picks an AI by team policy, streams answers, supports tools, switches AI when one fails, and enforces rate limits and monthly budgets. It hides private details, refuses blocked topics and checks JSON answers.

## Run it (Windows)
1. Copy `.env.example` to `.env` and fill in the keys and model names.
2. `docker compose up -d`
3. `python -m venv .venv`
4. `.venv\Scripts\python -m pip install -r requirements.txt`
5. `.venv\Scripts\python -m scripts.migrate` (creates the tables; run it again after a new file in `db/`)
6. `.venv\Scripts\python -m scripts.create_team my-team` (prints the team key once). Add `cheapest` or `fastest` after the name to change the policy. Limits are optional: `--rpm 60 --token-budget 100000 --budget-inr 50`.
7. `.venv\Scripts\python -m uvicorn gateway.main:app --port 8000`

To put it online, see `docs/DEPLOY.md`.

Tests, with fake AIs: `.venv\Scripts\python -m pytest -q`. Tests use a pretend AI, to save money and to create failures. The running app uses real AIs.

Real checks, use quota and need a running gateway: `.venv\Scripts\python -m scripts.check_gateway`, `.venv\Scripts\python -m scripts.check_limits` and `.venv\Scripts\python -m scripts.check_guardrails`

Our own time per request, with a fake AI: `.venv\Scripts\python -m scripts.measure_overhead`

Test addresses `/api/eval/team` and `/api/eval/providers`: set `EVAL_HOOKS=true` in `.env`. They have no password, so anyone who finds them can create a team.
