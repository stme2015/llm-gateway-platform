# Put the gateway online

Three free services: Neon (Postgres), Upstash (Redis) and Render (runs the gateway).
Choose regions close to each other, because every request talks to Redis twice.

## Before you start
- `.env` must never be in the repository. Check the list of files before you push.
- Never paste a key into a file, a chat or a screenshot. Keys go only into Render's Environment page.

## 1. Neon
1. Create a project.
2. Press **Connect**, turn **Connection pooling** off, and copy the address. The host name must not contain `-pooler`: our start script uses a lock that does not work through the pooler.
3. This is `DATABASE_URL`. Use it as it is. The gateway removes `channel_binding` by itself.

The tables are created when the gateway starts.

## 2. Upstash
1. Create a Redis database.
2. Copy the address that starts with `rediss://` (two s, so it is encrypted). Do not copy the REST address, which starts with `https://`.
3. This is `REDIS_URL`.
4. Leave **Eviction** off. With eviction on, Redis could delete a team's budget to save space.

## 3. Render
1. Push the project to GitHub.
2. In Render choose **New**, then **Web Service**, and select the repository.
3. Language: **Docker**. If the `Dockerfile` is not at the top of the repository, set **Root Directory** to its folder.
4. Instance type: **Free**.
5. Health Check Path: `/health`
6. Add the variables below, then create the service.

| Variable | Needed | What it is |
|---|---|---|
| `DATABASE_URL` | yes | the address from Neon |
| `REDIS_URL` | yes | the address from Upstash |
| `GROQ_API_KEY` | at least one of these four | key from Groq |
| `GEMINI_API_KEY` | | key from Google |
| `SARVAM_API_KEY` | | key from Sarvam |
| `GNANI_API_KEY` | | key from Gnani |
| `EVAL_HOOKS` | for the test program | `true` opens `/api/eval/...` |
| `ADMIN_PASSWORD` | for changes | a long password you make up. Without it, nobody can save prompts, promote, change teams or start an eval |
| `USD_TO_INR` | no | rupees for one dollar |
| `CACHE` | no | `false` turns answers from memory off for all teams |

Do not set `PORT`: Render gives it. Model names have defaults, so they are not needed.

## 4. Check it
1. Open `https://<your-service>.onrender.com/health`. It must show the names of your AIs.
2. In Render's Logs, look for `Database files run: 001_teams.sql, ...` on the first start.
3. If `EVAL_HOOKS` is `true`, open `/api/eval/providers`. It must show the same names.

## If it does not start
| In the log | Reason |
|---|---|
| `scripts.migrate` failed | `DATABASE_URL` is wrong, or a file in `db/` has a mistake |
| `A program stopped, so everything stops.` | the reason is in the lines above it |
| answers are 503 `limits_unavailable` | `REDIS_URL` is wrong, or Upstash cannot be reached |
| answers are 503 `no_provider` | no `_API_KEY` is set |

## Good to know
- **Sleep:** Render's free plan sleeps after 15 minutes without visitors and takes about a minute to wake. The first question after that may fail for an impatient program. A free uptime service that opens `/health` every 10 minutes keeps it awake. `/health` does not use Neon or Upstash.
- **Upstash limit:** 500,000 commands a month. The worker checks for new traces every 15 seconds, which is 172,800 commands in 30 days. One answered request uses 17 or 18. So there is room for about 18,000 requests a month. `WORKER_SECONDS=30` saves half of the worker's commands.
- **Demo team:** the gateway creates the team `demo` at start, with 30 requests a minute and 20 rupees a month. Anyone can use it without a key, and can use up the free AI calls of the day for all teams.
- **One gateway for each database:** every start makes a new demo key. If a second gateway starts on the same database, the demo of the first one stops working until it restarts.
- **Eval run:** `POST /api/evals/runs` with the header `X-Admin-Password`. A full run makes 60 AI calls and takes about 4 to 5 minutes. Keep the site awake until its status is `done`. If it sleeps, the run continues at the next start. At most 2 runs a day.
- **Open pages:** `/api/summary` and `/api/traces` need no key. Anyone can read the first 300 letters of every question and answer. Phone, email, Aadhaar and PAN are hidden, but names and addresses are not.
- **Neon space:** old traces are never deleted, so the free space fills up slowly.
- **Test addresses:** with `EVAL_HOOKS=true`, anyone who finds `/api/eval/team` can create a team with 50 rupees. Set it to `false` when testing is over.
- **Restart:** budgets stay, because they are in Upstash. The circuit breaker and the measured times start again.
- **One copy only:** the circuit breaker is in memory, so do not raise the number of instances.
