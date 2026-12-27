"use strict";

const SAVED_LETTERS = 300;
const SAMPLES = [
  "Where is my order?",
  "My number is 9876543210, please call me",
  "मेरा नंबर ९८७६५४३२१० है",
  "What is your refund policy?",
];

// Calls onPiece for each piece of text, as soon as it arrives.
async function readStream(response, onPiece) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let waiting = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) throw new Error("The connection ended before the answer was complete.");
    waiting += value;
    const events = waiting.split("\n\n");
    waiting = events.pop(); // The last one may be only half here.
    for (const event of events) {
      if (!event.startsWith("data:")) continue;
      const text = event.slice(5).trim();
      if (text === "[DONE]") return;
      const data = JSON.parse(text);
      if (data.error) throw new Error(data.error.message);
      const piece = data.choices?.[0]?.delta?.content;
      if (piece) onPiece(piece);
    }
  }
}

function showTrace(trace) {
  const asked = trace.tries.some(wasAsked) || trace.cache_hit;
  show(byId("saw"), asked ? trace.question || "" : "No AI was asked.");
  const cut = [...(trace.question || "")].length >= SAVED_LETTERS;
  byId("saw-note").textContent = !asked ? "" :
    `Private details hidden: ${trace.hidden}.` +
    (cut ? ` Only the first ${SAVED_LETTERS} letters are saved.` : "");
  show(byId("journey"), journey(trace),
    el("p", { class: "quiet" },
      `Cost: ${traceCost(trace)}. `, `Text used: ${trace.input_tokens} in, ${trace.output_tokens} out `,
      el("span", { class: "tech" }, "tokens"), `. Team: ${trace.team}. `,
      traceLink(trace.id, "Open the full trace")));
}

function clearResult(question) {
  byId("result").hidden = false;
  byId("problem").hidden = true;
  show(byId("answer"));
  show(byId("typed"), question);
  show(byId("saw"), el("span", { class: "quiet" }, "Waiting for the trace"));
  show(byId("journey"), el("p", { class: "quiet" }, "This appears about 15 seconds after the answer."));
  byId("saw-note").textContent = "";
  byId("answer-status").textContent = "Waiting for the first piece";
}

async function ask(question) {
  const started = performance.now();
  const headers = { "Content-Type": "application/json", ...keyHeaders() };
  if (byId("chaos").value) headers["X-Tomato-Chaos"] = `fail-provider=${byId("chaos").value}`;
  const status = byId("answer-status");
  let traceId = null;
  try {
    const response = await fetch("/api/demo/chat/completions", {
      method: "POST",
      headers,
      body: JSON.stringify({
        model: byId("policy").value, stream: true, messages: [{ role: "user", content: question }],
      }),
    });
    traceId = response.headers.get("x-tomato-trace-id");
    if (!response.ok) throw await readError(response);
    const who = `${response.headers.get("x-tomato-provider")}, ${response.headers.get("x-tomato-model")}`;
    const saved = response.headers.get("x-tomato-cache") === "hit";
    const backup = response.headers.get("x-tomato-fallback") === "true" ? " (backup AI)" : "";
    let first = null;
    await readStream(response, (piece) => {
      first ??= performance.now() - started;
      byId("answer").append(piece);
      status.textContent = `${who}${backup} is answering`;
    });
    status.textContent = (saved ? `Answered from memory. The saved answer was written by ${who}.`
      : `Answered by ${who}${backup}.`) + ` Seen from this browser: ` +
      `first piece after ${time(first)}, complete after ${time(performance.now() - started)}.`;
  } catch (problem) {
    status.textContent = "";
    byId("problem").textContent = problem.message;
    byId("problem").hidden = false;
    // A request without a valid key is not saved, so there is no trace to wait for.
    if (problem.code === "invalid_api_key") traceId = null;
  }
  return traceId;
}

byId("ask").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = byId("question").value.trim();
  if (!question) return;
  const button = byId("send");
  button.disabled = true;
  clearResult(question);
  const traceId = await ask(question);
  try {
    if (!traceId) throw new Error("There is no trace for this question.");
    showTrace(await waitForTrace(traceId));
  } catch (problem) {
    show(byId("saw"), el("span", { class: "quiet" }, "Not known"));
    show(byId("journey"), el("p", { class: "quiet" }, problem.message));
  }
  button.disabled = false;
});

for (const text of SAMPLES) {
  byId("samples").append(button(text, () => { byId("question").value = text; }, "link"));
}
setUpOwnKey();
getJson("/health").then((health) => {
  for (const name of new Set(health.providers)) {
    byId("chaos").append(el("option", { value: name }, name));
  }
}).catch(() => {});
