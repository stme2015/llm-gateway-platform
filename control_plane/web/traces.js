"use strict";

const FILTERS = { hours: "hours", team: "team", provider: "provider", result: "status", fallback: "fallback" };
const session = new URLSearchParams(location.search).get("session");

let traces = [];
let next = null;
let round = 0;

function resultText(trace) {
  if (trace.error === "customer_left") return term("The visitor left early", trace.error);
  if (trace.status >= 500 || trace.error === "stream_broken") {
    return el("span", { class: "bad" }, term("Failed", trace.error || String(trace.status)));
  }
  if (trace.status >= 400) return term("Refused", trace.error || String(trace.status));
  return "Answered";
}

function showList() {
  byId("more").hidden = next === null;
  if (!traces.length) return show(byId("list"), el("p", { class: "quiet" }, NO_DATA));
  show(byId("list"), table([
    ["Time"], ["Question", "newest message"], ["Team"], ["AI", "provider"], ["Result", "status"],
    ["Backup", "fallback"], ["Time taken", "latency", "number"], ["Cost", "₹", "number"],
  ], traces.map((trace) => [
    traceLink(trace.id, dateTime(trace.created_at)),
    trace.question || "",
    trace.team,
    trace.provider || (trace.cache_hit ? "Memory" : "None"),
    resultText(trace),
    trace.fallback === null ? "" : trace.fallback ? "Used" : "No",
    time(trace.total_ms),
    rupees(trace.cost_inr) + (trace.provider === "gnani" ? " (estimated)" : ""),
  ])));
}

async function load(more) {
  // A slow old answer must not replace a newer one.
  const mine = ++round;
  const query = new URLSearchParams();
  for (const [id, name] of Object.entries(FILTERS)) {
    if (byId(id).value) query.set(name, byId(id).value);
  }
  if (session) query.set("session", session);
  if (more) query.set("before", next);
  say(byId("status"), "Loading");
  try {
    const data = await getJson(`/api/traces?${query}`);
    if (mine !== round) return;
    traces = more ? traces.concat(data.traces) : data.traces;
    next = data.next;
    showList();
    say(byId("status"), `${traces.length} shown. A new trace needs up to 15 seconds.`);
  } catch (problem) {
    if (mine === round) say(byId("status"), problem.message, true);
  }
}

function addOptions(id, names) {
  for (const name of names) byId(id).append(el("option", { value: name }, name));
}

for (const id of Object.keys(FILTERS)) byId(id).addEventListener("change", () => load(false));
byId("refresh").addEventListener("click", () => load(false));
byId("more").addEventListener("click", () => load(true));
byId("session").hidden = !session;
getJson("/api/summary?hours=720")
  .then((data) => addOptions("team", data.spend_by_team.map((team) => team.team))).catch(() => {});
getJson("/health").then((data) => addOptions("provider", data.providers)).catch(() => {});
load(false);
