"use strict";

let teams = [];
let testTeamsOpen = false;
let changing = null; // The team in the form, or null for a new team.

function limit(value, text) {
  return value === null ? "No limit" : text(value);
}

function showTeams() {
  const tests = teams.filter((team) => isTestTeam(team.name));
  const shown = testTeamsOpen ? teams : teams.filter((team) => !isTestTeam(team.name));
  const status = byId("status");
  say(status, `${teams.length - tests.length} teams. `);
  if (tests.length) {
    status.append(`${tests.length} test teams are ${testTeamsOpen ? "shown" : "hidden"}. `,
      button(testTeamsOpen ? "Hide them" : "Show them", () => {
        testTeamsOpen = !testTeamsOpen;
        showTeams();
      }, "link"));
  }
  if (!shown.length) return show(byId("list"), el("p", { class: "quiet" }, NO_DATA));
  show(byId("list"), table([
    ["Team"], ["AI chosen by", "policy"], ["Questions a minute", "rpm", "number"],
    ["Budget a month", "₹", "number"], ["Spent this month", "₹", "number"],
    ["Text a month", "tokens", "number"], ["Text used", "tokens", "number"],
    ["Questions", "requests", "number"], ["Blocked topics"],
    ["Answers from memory", "cache"], ["Limits"],
  ], shown.map((team) => [
    team.name,
    POLICIES[team.policy] || team.policy,
    team.rpm === null ? "No key" : String(team.rpm),
    limit(team.budget_inr, rupees),
    rupees(team.this_month.spend_inr),
    limit(team.token_budget, (value) => value.toLocaleString("en-IN")),
    team.this_month.tokens.toLocaleString("en-IN"),
    String(team.this_month.requests),
    team.blocked_topics.join(", ") || "None",
    team.cache_on ? `${percent(team.cache_cutoff)} alike, ${team.cache_ttl_hours} h` : "Off",
    button("Change", () => fillForm(team), "link"),
  ])));
}

async function load() {
  const found = [];
  let next = null;
  do {
    const page = await getJson(`/api/teams?limit=100${next ? `&before=${next}` : ""}`);
    found.push(...page.teams);
    next = page.next;
  } while (next);
  teams = found;
  showTeams();
}

function fillForm(team) {
  changing = team;
  byId("form-title").textContent = team ? `Change the limits of ${team.name}` : "Create a team";
  byId("send").textContent = team ? "Save the limits" : "Create team";
  byId("cancel").hidden = !team;
  byId("name").value = team ? team.name : "";
  byId("name").disabled = Boolean(team);
  byId("policy").value = team ? team.policy : "best_quality";
  byId("rpm").value = team ? team.rpm ?? "" : 60;
  byId("budget").value = team?.budget_inr ?? "";
  byId("tokens").value = team?.token_budget ?? "";
  byId("cache-on").value = team ? String(team.cache_on) : "true";
  byId("cutoff").value = team?.cache_cutoff ?? "";
  byId("hours").value = team?.cache_ttl_hours ?? "";
  byId("topics").value = team ? team.blocked_topics.join("\n") : "";
  byId("password").value = "";
  say(byId("form-status"), "");
  if (team) byId("form-title").scrollIntoView();
}

function readForm() {
  const numberOrNull = (id) => (byId(id).value === "" ? null : Number(byId(id).value));
  const fields = {
    policy: byId("policy").value,
    rpm: Number(byId("rpm").value),
    budget_inr: numberOrNull("budget"),
    token_budget: numberOrNull("tokens"),
    blocked_topics: byId("topics").value.split("\n").map((t) => t.trim()).filter(Boolean),
    cache_on: byId("cache-on").value === "true",
  };
  // An empty field is not sent, so the usual value stays.
  if (byId("cutoff").value !== "") fields.cache_cutoff = Number(byId("cutoff").value);
  if (byId("hours").value !== "") fields.cache_ttl_hours = Number(byId("hours").value);
  return fields;
}

// The key exists only in this page. It is gone when the page is left or the box is closed.
function showKey(team) {
  const box = byId("new-key");
  show(box,
    el("p", null, `The key of ${team.name}. Copy it now: it is shown only once.`),
    el("p", { class: "key" }, team.api_key),
    button("I have copied it", () => { show(box); box.hidden = true; }));
  box.hidden = false;
  box.scrollIntoView({ block: "center" });
}

byId("team-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const password = byId("password").value;
  byId("send").disabled = true;
  try {
    if (changing) {
      const { name } = await sendChange("PATCH", `/api/teams/${changing.id}`, readForm(), password);
      fillForm(null);
      say(byId("form-status"), `The limits of ${name} are saved. They work within 10 seconds.`);
    } else {
      const body = { name: byId("name").value, ...readForm() };
      showKey(await sendChange("POST", "/api/teams", body, password));
      fillForm(null);
    }
    await load();
  } catch (problem) {
    say(byId("form-status"), problem.message, true);
  }
  byId("send").disabled = false;
});
byId("cancel").addEventListener("click", () => fillForm(null));
load().catch((problem) => say(byId("status"), problem.message, true));
