"use strict";

const EVAL_PROMPT = "refund-check";
const RUN_STATUS = {
  waiting: "Waiting to start", running: "Running", done: "Finished", not_started: "Could not start",
};
let timer = null;

// ---------- Versions ----------

async function loadVersions() {
  const name = byId("prompt").value;
  const data = await getJson(`/api/prompts/${encodeURIComponent(name)}`);
  if (name !== byId("prompt").value) return null;
  show(byId("versions"), table(
    [["Version"], ["Saved"], ["In use", "live"], ["Text"]],
    data.versions.map((version) => [
      String(version.version),
      dateTime(version.created_at),
      version.live ? el("strong", null, "Live") : button("Make live", () => makeLive(name, version.version)),
      el("details", null, el("summary", null, "Show the text"),
        el("div", { class: "text" }, version.text)),
    ])));
  return data.versions;
}

function makeLive(name, version) {
  confirmChange(byId("change"), `Make version ${version} of "${name}" live?`, "Make live",
    async (password) => {
      await sendChange("POST", `/api/prompts/${name}/promote`, { version }, password);
      await loadVersions();
      say(byId("status"), `Version ${version} is live. All requests use it within 10 seconds.`);
    });
}

async function choosePrompt() {
  show(byId("change"));
  say(byId("status"), "");
  say(byId("save-status"), "");
  try {
    const versions = await loadVersions();
    if (versions) byId("text").value = versions[0].text;
  } catch (problem) {
    say(byId("status"), problem.message, true);
  }
}

byId("save").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = byId("prompt").value;
  byId("save-button").disabled = true;
  try {
    const saved = await sendChange("POST", `/api/prompts/${name}/versions`,
      { text: byId("text").value }, byId("password").value);
    byId("password").value = "";
    say(byId("save-status"), `Version ${saved.version} is saved. It is not live yet.`);
    await loadVersions();
    if (name === EVAL_PROMPT) await loadEvalVersions();
  } catch (problem) {
    say(byId("save-status"), problem.message, true);
  }
  byId("save-button").disabled = false;
});

// ---------- Evals ----------

async function loadEvalVersions() {
  const { versions } = await getJson(`/api/prompts/${EVAL_PROMPT}`);
  for (const [id, chosen] of [["first", versions[1]], ["second", versions[0]]]) {
    show(byId(id), ...versions.map((v) =>
      el("option", { value: v.version }, `Version ${v.version}${v.live ? " (live)" : ""}`)));
    byId(id).value = (chosen || versions[0]).version;
  }
}

async function loadRuns(chosen) {
  const { runs } = await getJson("/api/evals/runs");
  if (!runs.length) {
    show(byId("runs"));
    return say(byId("run-status"), NO_DATA);
  }
  show(byId("runs"), ...runs.map((run) =>
    el("option", { value: run.id }, `Run ${run.id}, ${dateTime(run.created_at)}`)));
  if (chosen) byId("runs").value = chosen;
  await loadRun();
}

function caseCell(result) {
  if (!result) return "";
  const text = result.outcome === "error"
    ? `Error: ${result.error}` : `${result.decision}, ${result.outcome}`;
  return el("div", null,
    el("span", { class: result.outcome === "correct" ? "" : "bad" }, text), " ",
    result.trace_id ? traceLink(result.trace_id, "trace") : null);
}

function showRun(run) {
  const total = run.calls_total / (run.versions.length * run.models.length);
  const pairs = table([
    ["AI", "model"], ["Prompt", "version"], ["Correct", "count", "number"], ["Wrong", "count", "number"],
    ["Errors", "count", "number"], ["Right decisions", "accuracy", "number"],
    ["Half answered within", "p50 latency", "number"], ["Cost", "₹", "number"],
  ], run.pairs.map((pair) => [
    pair.model, `Version ${pair.version}`, `${pair.correct} of ${total}`, String(pair.wrong),
    String(pair.errors), percent(pair.accuracy), time(pair.p50_ms), rupees(pair.cost_inr),
  ]));

  const columns = run.models.flatMap((model) => run.versions.map((version) => ({ model, version })));
  const cases = table(
    [["Case"], ["Right decision", "expected"], ...columns.map((c) => [`Version ${c.version}`, c.model])],
    run.cases.map((item) => [
      el("details", null, el("summary", null, `${item.id}. ${item.message}`),
        el("div", { class: "text tech" }, item.facts)),
      item.expected,
      ...columns.map((c) => caseCell(run.results.find((r) =>
        r.case_id === item.id && r.model === c.model && r.version === c.version))),
    ]));
  show(byId("run-result"),
    run.pairs.length ? pairs : el("p", { class: "quiet" }, NO_DATA),
    el("p", { class: "quiet" },
      `Each row has ${total} cases. A gap of one case can be luck. Errors are not counted as wrong decisions.`),
    el("h3", null, "Every case"), cases);
}

async function loadRun() {
  clearTimeout(timer);
  const id = byId("runs").value;
  try {
    const run = await getJson(`/api/evals/runs/${id}`);
    if (id !== byId("runs").value) return;
    say(byId("run-status"), `${RUN_STATUS[run.status]}. ${run.calls_done} of ${run.calls_total} calls done. `);
    if (run.status === "waiting" || run.status === "running") {
      byId("run-status").append(el("progress", {
        max: run.calls_total, value: run.calls_done, "aria-label": "Progress of the eval",
      }));
      timer = setTimeout(loadRun, 5000);
    }
    // Drawing the table again would close a case that the visitor has just opened.
    if (!byId("run-result").querySelector("details[open]") || byId("run-result").dataset.run !== id) {
      showRun(run);
      byId("run-result").dataset.run = id;
    }
  } catch (problem) {
    say(byId("run-status"), problem.message, true);
    timer = setTimeout(loadRun, 15000);
  }
}

byId("run").addEventListener("click", () => {
  const versions = [Number(byId("first").value), Number(byId("second").value)];
  confirmChange(byId("start"),
    `Compare versions ${versions.join(" and ")}? This makes 60 real AI calls.`, "Run eval",
    async (password) => {
      const { id } = await sendChange("POST", "/api/evals/runs", { versions }, password);
      await loadRuns(id);
    });
});
byId("runs").addEventListener("change", loadRun);
byId("prompt").addEventListener("change", choosePrompt);

async function start() {
  const { prompts } = await getJson("/api/prompts");
  show(byId("prompt"), ...prompts.map((p) => el("option", { value: p.name }, p.name)));
  await choosePrompt();
}
start().catch((problem) => say(byId("status"), problem.message, true));
loadEvalVersions().catch((problem) => say(byId("run-status"), problem.message, true));
loadRuns().catch((problem) => say(byId("run-status"), problem.message, true));
