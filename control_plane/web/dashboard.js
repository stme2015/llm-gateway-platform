"use strict";

function fact(label, technical, value, note) {
  const none = value === null || value === NO_DATA;
  return el("div", null, el("dt", null, term(label, technical)),
    el("dd", none ? { class: "none" } : null, none ? NO_DATA : value,
      !none && note ? el("span", { class: "tech" }, note) : null));
}

function showFacts(data) {
  const any = data.requests > 0;
  const count = (value) => (any ? String(value) : null);
  show(byId("facts"),
    fact("Questions received", "requests", count(data.requests)),
    fact("Half are answered within", "p50 latency", time(data.p50_ms)),
    fact("95 of 100 are answered within", "p95 latency", time(data.p95_ms)),
    fact("Failed", "error rate", percent(data.error_rate), `${data.errors} of ${data.requests}`),
    fact("Refused by a rule or limit", "4xx", count(data.refused)),
    fact("Answered by a backup AI", "fallback", count(data.fallbacks)),
    fact("Time we add ourselves", "overhead p95", time(data.overhead_p95_ms)),
    fact("Answered from memory", "cache hit rate", percent(data.cache_hit_rate)),
    fact("Records lost", "dropped traces", any || data.dropped_traces ? String(data.dropped_traces) : null),
  );
}

let testTeamsOpen = false;

function teamRow(name, teams) {
  const sum = (field) => teams.reduce((total, team) => total + team[field], 0);
  return [name, String(sum("requests")), sum("tokens").toLocaleString("en-IN"),
    rupees(sum("spend_inr"))];
}

function showTeams(data) {
  if (!data.spend_by_team.length) return show(byId("teams"), el("p", { class: "quiet" }, NO_DATA));
  const tests = data.spend_by_team.filter((team) => isTestTeam(team.team));
  const others = data.spend_by_team.filter((team) => !isTestTeam(team.team));
  const rows = others.map((team) => teamRow(team.team, [team]));
  if (tests.length) {
    const link = button(testTeamsOpen ? "Hide them" : `Show all ${tests.length}`, () => {
      testTeamsOpen = !testTeamsOpen;
      showTeams(data);
    }, "link");
    rows.push(teamRow(el("span", null, "Test teams ", link), tests));
    if (testTeamsOpen) {
      rows.push(...tests.map((team) => teamRow(el("span", { class: "tech" }, team.team), [team])));
    }
  }
  rows.push(teamRow("All teams", data.spend_by_team).map((cell) => el("strong", null, cell)));
  const children = [table([
    ["Team"], ["Questions", "requests", "number"], ["Text used", "tokens", "number"],
    ["Spend", "₹", "number"],
  ], rows)];
  if (data.ai_health.some((ai) => ai.provider === "gnani" && ai.tries > ai.failures)) {
    children.push(el("p", { class: "quiet" },
      "Gnani answered in this period. Its part of these ₹ amounts is estimated."));
  }
  show(byId("teams"), ...children);
}

function showHealth(data) {
  if (!data.ai_health.length) return show(byId("health"), el("p", { class: "quiet" }, NO_DATA));
  show(byId("health"), table([
    ["AI", "provider and model"], ["Now", "circuit breaker"], ["Times asked", "tries", "number"],
    ["Failed", "failures", "number"], ["Average time", "latency", "number"],
  ], data.ai_health.map((ai) => [
    term(ai.provider, ai.model),
    ai.state === "resting" ? `Resting after failures, ${ai.rest_seconds} s left` : "Ready",
    ai.tries ? String(ai.tries) : NO_DATA,
    ai.tries ? String(ai.failures) : NO_DATA,
    time(ai.average_ms),
  ])));
}

async function load() {
  const status = byId("status");
  status.className = "quiet";
  status.textContent = "Loading";
  try {
    const data = await getJson(`/api/summary?hours=${byId("hours").value}`);
    showFacts(data);
    showTeams(data);
    showHealth(data);
    status.textContent = `Updated at ${new Date().toLocaleTimeString()}`;
  } catch (problem) {
    status.className = "bad";
    status.textContent = `The numbers could not be loaded. ${problem.message}`;
  }
}

byId("hours").addEventListener("change", load);
byId("refresh").addEventListener("click", load);
load();
