# Architecture

How the platform is built, and why.

## High-level architecture

```mermaid
flowchart LR
    Teams["Teams (API key)"] --> GW["Gateway"]
    UI["Control Plane UI (6 screens)"] --> GW
    Agent["Refund Agent"] --> GW

    GW <-->|"rate limits, budgets, trace queue"| Redis[("Redis")]
    GW <-->|"teams, prompts, cache, refunds"| PG[("Postgres")]

    GW -->|"order set by the team's policy"| AI["AI Providers: Groq, Gemini, Sarvam, Gnani"]

    Redis -->|"queued traces"| Worker["Worker"]
    Worker -->|"save traces & evals"| PG
    Worker -->|"asks eval questions"| GW
```

## Request hot path

```mermaid
flowchart TD
    Req["Incoming Request"] --> Key["1. Check Team Key"]
    Key -->|"invalid"| R401["401 Unauthorized"]
    Key -->|"valid"| PII["2. Hide Private Details (Phone, Email, Aadhaar, PAN)"]
    PII --> Block["3. Check Blocked Topics"]
    Block -->|"blocked"| R400["400 Refused"]
    Block -->|"allowed"| Limit["4. Rate Limit & Reserve Budget (Redis)"]
    Limit -->|"exceeded"| R429["429 Rate / Budget Limit"]
    Limit -->|"ok"| Cache["5. Semantic Cache Check (Postgres + AI Judge)"]
    Cache -->|"hit"| Resp["7. Return Answer & Settle Budget"]
    Cache -->|"miss"| Route["6. Choose an AI by the team's policy, switch if it fails"]
    Route -->|"circuit breaker / retry"| Route
    Route -->|"answer"| Resp
    Resp -->|"async"| Trace["8. Queue Trace in Redis -> Worker saves to Postgres"]
```

A blocked word is refused at step 3. If no word matches, a small AI checks the topic after step 4.

The control plane is the set of screens and API paths for prompts, evals, teams and traces.

Online, everything shares one free container with two programs: the gateway (with the screens and the refund agent) and the worker.

## Data model

| Tables | What they hold |
|---|---|
| `teams`, `api_keys` | Routing policy, budgets and blocked topics. Keys are saved only as a hash. |
| `traces` | One row for each request: AI, tokens, cost, times and errors. |
| `prompts`, `prompt_labels` | Every version of a prompt, and which one is live. |
| `eval_runs`, `eval_results` | Each test of two prompt versions, and each answer in it. |
| `cached_answers` | Saved answers of each team, with a vector for the meaning. |
| `orders`, `refunds` | Sample orders, and the refunds given. |

Redis holds what must be fast and exact: requests in the last minute, budgets, and traces waiting for the worker.

## Trade-offs

| What we chose | What we gave up | Why |
|---|---|---|
| Set budget aside before the call, correct it after | A high guess can refuse a request that would have fit | 50 requests at once cannot all pass a small budget |
| Save traces in the background | Traces in memory are lost in a crash | A slow database never makes a customer wait |
| Circuit breaker in memory | Only one copy of the gateway can run | Simple and fast |
| Hide private details with our own rules | Unusual forms can be missed | An AI would have to see the details to find them |
| Check a saved answer in several ways | New questions take longer | A wrong saved answer is worse than a slow one |
| Our code decides refunds, not the AI | Cases outside the rules are refused or go to a human | Nobody can talk the AI into a refund |

## Four questions

### Where does the hot path end?

When the customer has the full answer and the budget is corrected. Saving the trace and the cached answer happens in the background.

### When does the circuit breaker open and close?

It opens after 3 failures in a row. That model then rests for 30 seconds. After that, exactly one request tests it. If it works, the breaker closes. If not, the model rests again. Chaos tests and bad requests do not count as failures.

### How does the cache avoid wrong answers?

It searches only the same team's answers. If the words differ, three checks must all pass:

1. The meaning is at least 0.94 alike.
2. Numbers, IDs, "not" words and question words are the same.
3. A small AI says that the saved answer fits the new question.

Any doubt means a new answer. The cache is never used for tool calls, long chats or hidden private details. In our test of 20 question pairs, 9 saved answers were served and all 9 were right.

### What breaks first at 10 times the traffic?

We have not measured 10 times the traffic. We did test 50 streams at once on our own computer, with a fake AI. No request failed, but the p95 of the gateway's own time was 300 to 848 ms. We expect this order:

1. The free AI limits. Groq allows 100 requests a day for each model. Fix: a paid plan.
2. The free Redis limit, at about 18,000 requests a month. Fix: a paid plan.
3. The single gateway process. Fix: move the circuit breaker to Redis, then run more copies.