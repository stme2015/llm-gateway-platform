"use strict";
// Text from the API is only ever added with append(), which never reads it as HTML.

const NO_DATA = "No data yet";
const POLICIES = { best_quality: "Best quality", cheapest: "Cheapest", fastest: "Fastest" };

function byId(id) {
  return document.getElementById(id);
}

function el(tag, options, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(options || {})) node.setAttribute(name, value);
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function show(place, ...children) {
  place.replaceChildren(...children);
}

function button(text, onClick, kind) {
  const node = el("button", { type: "button", class: kind || "" }, text);
  node.addEventListener("click", onClick);
  return node;
}

// A plain label, with the technical name in small text beside it.
function term(label, technical) {
  return el("span", null, label, " ", el("span", { class: "tech" }, technical));
}

async function readError(response) {
  const body = await response.json().catch(() => null);
  const problem = new Error(body?.error?.message || `The server answered with ${response.status}.`);
  problem.code = body?.error?.code;
  problem.status = response.status;
  return problem;
}

async function getJson(path) {
  const response = await fetch(path);
  if (!response.ok) throw await readError(response);
  return response.json();
}

async function sendChange(method, path, body, password) {
  const response = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Admin-Password": password },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw await readError(response);
  return response.json();
}

function say(place, text, isProblem) {
  place.className = isProblem ? "bad" : "quiet";
  place.textContent = text;
}

function passwordInput() {
  return el("input", { type: "password", autocomplete: "off", required: "" });
}

// Asks for the password in the page itself. The password is not kept after the change.
function confirmChange(place, text, buttonText, change) {
  const input = passwordInput();
  const problem = el("p", { role: "alert" });
  const send = el("button", { class: "main" }, buttonText);
  const form = el("form", { class: "box confirm" }, el("p", null, text),
    el("div", { class: "controls" },
      el("label", null, el("span", null, "Admin password"), input), send,
      button("Cancel", () => show(place))), problem);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    send.disabled = true;
    try {
      await change(input.value);
      show(place);
    } catch (error) {
      say(problem, error.message, true);
      send.disabled = false;
    }
  });
  show(place, form);
  input.focus();
}

function time(ms) {
  if (ms === null || ms === undefined) return NO_DATA;
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)} s`;
  if (ms >= 100) return `${Math.round(ms)} ms`;
  return ms < 0.1 ? "under 0.1 ms" : `${ms.toFixed(1)} ms`;
}

function rupees(value) {
  if (value === null || value === undefined) return NO_DATA;
  return `₹${value.toFixed(value !== 0 && value < 1 ? 4 : 2)}`;
}

function dateTime(text) {
  return new Date(text).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "medium" });
}

// Our tests and checks create teams with these names.
function isTestTeam(name) {
  return /^(test|check|eval|measure)-/.test(name);
}

function newId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),
    (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function traceLink(id, text) {
  return el("a", { href: `/traces/${encodeURIComponent(id)}` }, text);
}

function percent(share) {
  return share === null || share === undefined ? NO_DATA : `${(share * 100).toFixed(1)}%`;
}

// Each column is [label, technical name, "number" for right-aligned text].
function table(columns, rows) {
  const heads = columns.map(([label, technical, kind]) =>
    el("th", { class: kind || "", scope: "col" }, technical ? term(label, technical) : label));
  const lines = rows.map((cells) =>
    el("tr", null, ...cells.map((cell, i) => el("td", { class: columns[i][2] || "" }, cell))));
  return el("div", { class: "scroll" },
    el("table", null, el("thead", null, el("tr", null, ...heads)), el("tbody", null, ...lines)));
}

// ---------- The journey of one request ----------

const OWN_STEPS = [
  ["Checked the key", ["key"]],
  ["Read the question", ["reading", "prompt"]],
  ["Hid private details", ["hiding"]],
  ["Checked the rules", ["checking"]],
  ["Chose an AI", ["choosing"]],
  ["Set aside and corrected the budget", ["limits"]],
  ["Looked in memory", ["cache"]],
];
const OTHER_STEPS = ["build", "cleaning", "other"];

function wasAsked(attempt) {
  return !(attempt.error || "").startsWith("skipped");
}

function tryStep(attempt, trace) {
  const who = `${attempt.provider}, ${attempt.model}`;
  if (!wasAsked(attempt)) return [`Skipped ${attempt.provider}`, "not asked", `${attempt.error}, ${attempt.model}`];
  if (attempt.error) return [`${attempt.provider} failed`, time(attempt.ms), `${attempt.error} ${attempt.model}`, "bad"];
  if (attempt.purpose === "topic check") {
    return [`${attempt.provider} checked the topic`, time(attempt.ms), who];
  }
  if (attempt.purpose === "cache vector") {
    const score = attempt.score === undefined ? "" : `, closest ${percent(attempt.score)} alike`;
    return ["Compared with saved questions", time(attempt.ms), `${attempt.result || ""}${score}, ${who}`];
  }
  if (attempt.purpose === "cache check") {
    return [`${attempt.provider} checked the saved answer`, time(attempt.ms), `${attempt.result}, ${who}`];
  }
  const text = trace.stream ? `first piece after ${time(attempt.ms)}` : time(attempt.ms);
  if (attempt.purpose === "repair") return [`${attempt.provider} repaired the answer`, text, who];
  if (trace.fallback) return [`Backup AI answered: ${attempt.provider}`, text, `fallback, ${who}`];
  return [`${attempt.provider} answered`, text, who];
}

function journey(trace) {
  const parts = trace.overhead_parts;
  const sum = (names) => names.reduce((total, name) => total + (parts[name] || 0), 0);
  const steps = OWN_STEPS
    .filter(([, names]) => names.some((name) => name in parts))
    .map(([label, names]) => [label, time(sum(names)), names.join(" + ")]);
  steps.push(...trace.tries.map((attempt) => tryStep(attempt, trace)));

  const inTries = trace.tries.reduce((total, attempt) => total + attempt.ms, 0);
  // The gateway pauses before it asks the same AI again, and does not save how long.
  const paused = trace.tries.some((attempt, i) => {
    const before = trace.tries[i - 1];
    return before?.error && wasAsked(before) && before.model === attempt.model;
  });
  const left = trace.total_ms - trace.overhead_ms - inTries;
  if (left >= 1) {
    const label = !trace.stream ? "Waited between tries"
      : paused ? "Waited between tries, and sent the rest of the answer"
      : "Sent the rest of the answer";
    steps.push([label, time(left), trace.stream ? "streaming" : "backoff"]);
  }
  steps.push(["Other work of our own", time(sum(OTHER_STEPS)), OTHER_STEPS.join(" + ")]);
  if (trace.cache_hit) steps.push(["Answered from memory", "no new answer needed", "cache hit"]);
  if (trace.error) steps.push(["Ended with a problem", `status ${trace.status}`, trace.error, "bad"]);

  const list = steps.map(([label, when, small, kind]) =>
    el("li", null, el("span", { class: kind || "" }, label),
      el("span", { class: "time" }, when), el("span", { class: "tech" }, small)));

  const times = el("p", { class: "times" });
  if (trace.stream && trace.fallback !== null) {
    times.append("Time to first piece: ", el("strong", null, time(trace.overhead_ms + inTries)),
      paused ? " plus a wait between tries, which is not measured" : "", ". ");
  }
  times.append("Total time: ", el("strong", null, time(trace.total_ms)), ". ",
    "Our own part: ", el("strong", null, time(trace.overhead_ms)), " ",
    el("span", { class: "tech" }, "gateway overhead"));
  return el("div", null, times, el("ol", { class: "journey" }, ...list));
}

function traceCost(trace) {
  const estimated = trace.tries.some((t) => t.provider === "gnani" && wasAsked(t));
  return rupees(trace.cost_inr) + (estimated ? " (estimated)" : "");
}

// The worker saves traces every few seconds, so a new one is not there at once.
async function waitForTrace(id) {
  for (let i = 0; i < 20; i++) {
    try {
      return await getJson(`/api/traces/${encodeURIComponent(id)}`);
    } catch (problem) {
      if (problem.status !== 404) throw problem;
    }
    await new Promise((done) => setTimeout(done, 2000));
  }
  throw new Error("The trace is not saved yet. Is the worker running?");
}

// ---------- A visitor's own team key ----------

const KEY_NAME = "own-team-key";

// sessionStorage belongs to one browser tab and is emptied when the tab closes.
function keyHeaders() {
  const key = sessionStorage.getItem(KEY_NAME);
  return key ? { Authorization: `Bearer ${key}` } : {};
}

function setUpOwnKey() {
  const input = byId("own-key");
  const refresh = () => {
    const own = sessionStorage.getItem(KEY_NAME) !== null;
    byId("key-status").textContent =
      own ? "You are using your own team key." : "You are using the shared demo team.";
    byId("forget-key").hidden = !own;
  };
  byId("key-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const key = input.value.trim();
    // A header can hold only these letters.
    if (!/^[\x21-\x7e]+$/.test(key)) {
      byId("key-status").textContent = "This does not look like a team key.";
      return;
    }
    sessionStorage.setItem(KEY_NAME, key);
    input.value = "";
    refresh();
  });
  byId("forget-key").addEventListener("click", () => {
    sessionStorage.removeItem(KEY_NAME);
    refresh();
  });
  refresh();
}
