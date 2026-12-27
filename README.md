# Tomato AI Platform

Built by Sridevi PT for India AI Open AccioJob, Round 2. Problem: Tomato AI Platform, the LLM gateway 40 teams ship on.

## What it is

Tomato AI Platform is one door between product teams and several AI companies. It picks an AI for each question, switches to another one if the first fails, controls spending, hides private details and records what happened. A small refund agent for a food delivery app runs through it, to show that it works.

Live link: https://tomato-ai-agent.onrender.com

## Try it in one minute

The site may sleep when nobody uses it. The first page can then take about a minute.

1. Open **Playground**. Ask any question. The answer appears piece by piece.
2. Ask "My number is 9876543210, when will my food come?". Look at "What the AI saw". The number is gone.
3. In "Pretend this AI is down", choose groq. Ask again. Another AI answers.
4. Open **Refund agent**. Write "My order ORD-102 came very late. I want my money back." The steps appear beside the chat.
5. Open **Traces**. Your questions are there after about 15 seconds.

## Test logins

Viewing and chatting need no login. The admin password is in the submission form.

## How it works

The five parts:

- **Gateway:** the door. Every AI question goes through it.
- **Control plane:** the screens, and the settings for teams and prompts.
- **Trace pipeline:** saves a record of every request. A background program, the worker, does this, so customers do not wait.
- **Eval runner:** compares two versions of a prompt on two AIs. It also runs in the worker.
- **Refund agent:** the sample app. It uses the gateway like any other team.

Postgres keeps teams, prompts and records, and Redis keeps limits, budgets and records that wait to be saved.

The path of one question:

1. The gateway checks the team key.
2. It hides phone numbers, emails, Aadhaar and PAN numbers.
3. It refuses blocked topics.
4. It checks the rate limit and sets some budget aside.
5. It looks for a saved answer to the same or a similar question.
6. If there is none, it asks the best AI for this team. If that AI fails, it asks the next one.
7. It sends the answer and corrects the budget to the real cost.
8. It leaves a record, called a trace. The worker saves it.

[ARCHITECTURE.md](ARCHITECTURE.md) explains the design and its trade-offs.

## The brief and what is built

"Built" means it works on the live site. Failures that cannot be forced there, such as retries, the circuit breaker and the JSON repair, are tested automatically with fake AIs. The token budget was also tested only that way. "Partly" means that something is missing or was not seen live, and the last column says what. Last checked on 27 December 2026.

| What the brief asks | Status | Where to see it |
|---|---|---|
| M1 Gateway: one API for several AIs, streaming, tool calls, team keys | Built | Playground, `/v1/chat/completions` |
| M2 Routing by policy, fallback, retries, circuit breaker, chaos header | Built | Playground, "Pretend this AI is down" |
| M3 Budgets, rate limits, clear 429 errors, real token counts | Built | Teams |
| M4 Semantic cache for each team, with a hit rate | Built | Dashboard |
| M5 Private details hidden, blocked topics, JSON check with one repair | Built | Playground, "What was hidden" |
| M6 Prompt versions, evals, promote without a deploy | Built | Prompts and evals |
| M7 A trace for each request, and a dashboard | Built | Traces, Dashboard |
| M8 Refund agent with tools, through the gateway | Built | Refund agent |
| G1 Admin screen for teams, keys, budgets and policies | Built | Teams |
| G2 Load test with 50 streams at once | Partly | Results, below |
| G3 Shadow traffic to a candidate model | Not built | |
| Bonus: an MCP server over the platform | Not built | |
| Bonus: A/B routing with online metrics | Not built | |
| Bonus: private details found in Hindi text | Built | Playground, "What was hidden" |

## Results

**Evals.** Run on the live site on 27 December 2026: 15 refund cases with 2 prompt versions on 2 AIs. 60 calls, no errors.

| AI | Prompt version 1 | Prompt version 2 |
|---|---|---|
| gpt-oss-20b | 8 of 15 right, typical time 504 ms, ₹0.077 | 15 of 15 right, typical time 527 ms, ₹0.118 |
| gemini-3.5-flash-lite | 11 of 15 right, typical time 833 ms, ₹0.179 | 14 of 15 right, typical time 785 ms, ₹0.247 |

Version 2 made more right decisions on both AIs, and cost more because it is longer. This is one run with 15 cases, so a difference of one case can be luck. The rupees are for all 15 cases, at list prices.

**Cache.** We scored 20 pairs of questions with real AIs: 10 with the same meaning, 10 tricky.

| | Answers served from memory | Right |
|---|---|---|
| With all checks | 9 | 9 |
| Without the AI check | 12 | 9 |

The same 20 pairs were used to choose the cutoff (0.94), so new questions may do worse.

On the live site, we sent 25 real questions on 27 December 2026. 16 of them could use the cache, and 5 were answered from memory: 3 repeated and 2 reworded. We chose these questions to test the cache, so this is not the hit rate of real customers. "500 rupees" and "5000 rupees" did not share an answer.

**Load test.** 50 streams at once, 500 requests, 3 runs, on one laptop with a fake AI. No request failed. The gateway's own time (p95) was 300 to 848 ms. Everything ran on the same laptop, so this includes its load.

For the live site we only know light use. In 24 hours it had 109 requests, almost all from our own checks. For 95 of 100, the gateway's own time was 20.7 ms or less. This is not a load test.

## Run it yourself

You need Python 3.11, Docker, and a key from at least one AI company. These commands are for Windows.

1. Copy `.env.example` to `.env`. Fill in your keys. Never share this file.
2. Start Postgres and Redis: `docker compose up -d`
3. Make a Python environment: `python -m venv .venv`
4. Install the libraries: `.venv\Scripts\python -m pip install -r requirements.txt`
5. Create the tables: `.venv\Scripts\python -m scripts.migrate`
6. Start the gateway: `.venv\Scripts\python -m uvicorn gateway.main:app --port 8000`
7. In a second window, start the worker: `.venv\Scripts\python -m worker.main`
8. Open http://127.0.0.1:8000

What is in `.env.example`:

| Name | What it is |
|---|---|
| `DATABASE_URL`, `REDIS_URL` | Where Postgres and Redis are. The given values fit step 2. |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `GNANI_API_KEY`, `SARVAM_API_KEY` | Keys from the AI companies. An empty one is not used. |
| `GROQ_MODEL` and the other three `_MODEL` names | May stay empty. Then our defaults are used. |
| `USD_TO_INR` | Rupees for one dollar, to count costs. |
| `EVAL_HOOKS` | `true` opens the two test addresses from the brief. |
| `CACHE` | `false` turns saved answers off. |
| `ADMIN_PASSWORD` | Needed for changes on the screens. Empty means no changes. |

To get a team key: `.venv\Scripts\python -m scripts.create_team my-team`. The key is shown once.

Tests, with fake AIs: `.venv\Scripts\python -m pytest -q`

Test a live site, with real AIs: `.venv\Scripts\python -m scripts.check_live https://your-site`

To put it online, see [docs/DEPLOY.md](docs/DEPLOY.md).

## Known limits

- **Questions are public.** Anyone can read the first 300 letters of every question and answer. Phone, email, Aadhaar and PAN are hidden. Names and addresses are not.
- **One free container.** The gateway, the worker and the refund agent share it. If one of the programs stops, all restart. It sleeps after 15 minutes without visitors.
- **Free AI limits.** Groq allows 10 questions a minute and 100 a day for each model. After that, the backup AIs answer.
- **One copy only.** The circuit breaker is in memory. Two copies of the gateway would not share it.
- **Open test address.** Until 31 January 2027, anyone can create a team at `/api/eval/team`, with any budget. If `budget_inr` is sent, that team has no cache, so that a budget test measures real spending.
- **Sample refunds.** No real money moves. "Sent to a human" only saves the request. Nobody gets a message.
- **Prices are list prices.** The Gnani price is an estimate. We use free plans, so the rupees shown are not a bill.

## AI usage log

I led this project and used Claude as my coding assistant. I decided what to build and in what order. Claude helped with the code. I approved each step before it was built, and tested it before going on.

**My work**

- Chose the four AI companies, and set up the accounts, keys and hosting.
- Reviewed and approved the plan for every step.
- Designed the look: six plain screens, one menu, no icons.
- Decided that anyone can view and chat without a login.
- Approved the refund rules and the correct answers for the 15 test cases.
- Left out voice, because spoken private details can't be hidden before they reach another company.
- Deployed the app, tested failover and blocked topics on the live site, and ran the 60-call prompt test.

**Claude's work**

- Wrote most of the code, tests and documents.
- Ran the automatic tests on my computer.

**AI inside the product**

Real AI models answer questions, check blocked topics and check saved answers. Automatic tests use fake ones.
