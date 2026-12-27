"use strict";

const SAVED_NOTE = "Only the first 300 letters are saved.";

function fact(label, technical, value) {
  const none = value === null || value === undefined;
  return el("div", null, el("dt", null, term(label, technical)),
    el("dd", none ? { class: "none" } : null, none ? NO_DATA : value));
}

function showTrace(trace) {
  const asked = trace.tries.some(wasAsked);
  show(byId("trace"),
    el("h2", null, term("The journey of this question", "trace")),
    journey(trace),
    el("h2", null, "Question and answer"),
    el("div", { class: "pair" },
      el("div", null, el("h3", null, asked ? "What the AI saw" : "The question (no AI was asked)"),
        el("div", { class: "text" }, trace.question || ""),
        el("p", { class: "tech" }, `Private details hidden: ${trace.hidden}. ${SAVED_NOTE}`)),
      el("div", null, el("h3", null, "The answer"),
        el("div", { class: "text" }, trace.answer || "There was no answer."),
        el("p", { class: "tech" }, SAVED_NOTE))),
    el("h2", null, "Details"),
    el("dl", { class: "facts" },
      fact("Answered by", "provider and model",
        trace.provider ? `${trace.provider}, ${trace.model}` : trace.cache_hit ? "Our memory" : "No AI"),
      fact("Backup AI used", "fallback",
        trace.fallback === null ? "No new answer" : trace.fallback ? "Yes" : "No"),
      fact("Answered from memory", "cache hit",
        trace.cache_hit === null ? "Not allowed for this question" : trace.cache_hit ? "Yes" : "No"),
      fact("Cost", "₹", traceCost(trace)),
      fact("Text used", "input and output tokens", `${trace.input_tokens} in, ${trace.output_tokens} out`),
      fact("Chosen by", "routing policy", POLICIES[trace.policy] || trace.policy || "Not chosen"),
      fact("Team", "team", trace.team),
      fact("Prompt", "name and version",
        trace.prompt ? `${trace.prompt}, version ${trace.prompt_version}` : "None"),
      fact("Result", "HTTP status", trace.error ? `${trace.status}, ${trace.error}` : String(trace.status))));
  if (trace.session) {
    byId("trace").append(el("p", null,
      el("a", { href: `/traces?session=${encodeURIComponent(trace.session)}` },
        "All traces of the same chat")));
  }
  say(byId("status"), `${dateTime(trace.created_at)}. Trace ID ${trace.id}`);
}

say(byId("status"), "Looking for the trace. A new one needs up to 15 seconds.");
waitForTrace(decodeURIComponent(location.pathname.split("/").pop()))
  .then(showTrace)
  .catch((problem) => say(byId("status"), problem.message, true));
