"use strict";

const MAX_HISTORY = 20;
const MAX_LETTERS = 2000;
const TOOL_NAMES = { find_order: "Looked up the order", give_refund: "Asked our code for a refund" };

let session = newId();
let history = [];
let number = 0;

// Our code allows one refund per order for each visitor and day.
function visitor() {
  if (!localStorage.getItem("visitor")) localStorage.setItem("visitor", newId());
  return localStorage.getItem("visitor");
}

function whatHappened(order) {
  let text = "Arrived on time";
  if (order.status === "never_came") text = "Never came";
  if (order.status === "on_the_way") text = "Still on the way";
  if (order.minutes_late > 0) text = `Came ${order.minutes_late} minutes late`;
  return order.problem ? `${text}, ${order.problem}` : text;
}

async function loadOrders() {
  try {
    const { orders } = await getJson("/api/refund/orders");
    if (!orders.length) return show(byId("orders"), el("p", { class: "quiet" }, NO_DATA));
    show(byId("orders"), table(
      [["Order"], ["Food"], ["Price", "₹", "number"], ["What happened"], ["Due"]],
      orders.map((order) => [
        button(order.order_id, () => {
          byId("message").value = `I want a refund for order ${order.order_id}.`;
          byId("message").focus();
        }, "link"),
        order.items, `₹${order.price_inr}`, whatHappened(order), order.due_at || "Not yet",
      ])));
  } catch (problem) {
    show(byId("orders"), el("p", { class: "bad" }, problem.message));
  }
}

function decisionText(decision) {
  const result = {
    refunded: `Refund given: ₹${decision.amount_inr}`,
    waiting_for_human: `Sent to a person to check: ₹${decision.amount_inr}. No money given yet`,
    refused: "No refund",
  }[decision.status] || decision.status;
  return el("div", null,
    el("p", null, el("strong", null, result), ` for ${decision.order_id} `,
      el("span", { class: "tech" }, decision.status)),
    el("p", null, `Rule used: ${decision.reason}`));
}

function aiSaid(data) {
  if (data.error) {
    return [el("h3", null, "No answer"), el("p", { class: "bad" }, data.error.message)];
  }
  // Without a last step that is a plain answer, the reply is one of the fixed texts of our code.
  const last = data.steps[data.steps.length - 1];
  const byAi = last && last.status === 200 && last.tools.length === 0;
  return [
    el("h3", null, byAi ? "The AI said" : "Our code wrote this reply"),
    el("div", { class: "text" }, data.reply),
    byAi ? null : el("p", { class: "tech" }, "The AI did not finish, so a fixed text was used."),
  ];
}

function showMessage(text, data) {
  const decisions = data.decisions || [];
  byId("chat").append(el("div", { class: "message" },
    el("p", { class: "text" }, el("strong", null, `Message ${number}. You wrote: `), text),
    el("div", { class: "pair" },
      el("div", null, ...aiSaid(data)),
      el("div", null, el("h3", null, "Our code decided"),
        ...(decisions.length ? decisions.map(decisionText)
          : [el("p", { class: "quiet" }, "No refund decision was made for this message.")])))));
}

function toolText(tool) {
  return el("details", null,
    el("summary", null, TOOL_NAMES[tool.name] || "Tried an unknown tool"),
    el("p", { class: "tech text" }, `${tool.name}(${tool.arguments})`),
    el("p", { class: "tech text" }, JSON.stringify(tool.result, null, 1)));
}

function showSteps(data) {
  const steps = (data.steps || []).map((step) => el("li", null,
    step.status === 200
      ? term(step.tools.length ? "The AI asked for a tool" : "The AI wrote the reply",
        `${step.provider}, ${step.model}`)
      : el("span", { class: "bad" }, `No AI answered (status ${step.status})`),
    ...step.tools.map(toolText),
    step.trace_id ? el("div", null, traceLink(step.trace_id, "Open the trace")) : null));
  byId("steps").append(el("h3", null, `Message ${number}`),
    steps.length ? el("ol", { class: "steps" }, ...steps) : el("p", { class: "quiet" }, "No steps"));
}

async function send(text) {
  const response = await fetch("/api/refund/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...keyHeaders() },
    body: JSON.stringify({ message: text, history, visitor: visitor(), session }),
  });
  const data = await response.json().catch(() => null);
  if (!data) throw new Error(`The server answered with ${response.status}.`);
  return data;
}

function clearChat() {
  session = newId();
  history = [];
  number = 0;
  show(byId("chat"), el("p", { class: "quiet" }, "No messages yet"));
  show(byId("steps"), el("p", { class: "quiet" }, "The steps appear here after your first message."));
  byId("status").textContent = "";
}

byId("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = byId("message").value.trim();
  if (!text) return;
  const buttons = [byId("send"), byId("new-chat")];
  buttons.forEach((b) => { b.disabled = true; });
  say(byId("status"), "The agent is working. This can take some seconds.");
  try {
    const data = await send(text);
    if (number === 0) {
      show(byId("chat"));
      show(byId("steps"), el("p", null,
        el("a", { href: `/traces?session=${session}` }, "All traces of this chat"), " ",
        el("span", { class: "tech" }, "a new trace needs up to 15 seconds")));
    }
    number += 1;
    showMessage(text, data);
    showSteps(data);
    if (data.reply) {
      history.push({ role: "user", content: text },
        { role: "assistant", content: data.reply.slice(0, MAX_LETTERS) });
      history = history.slice(-MAX_HISTORY);
      byId("message").value = "";
    }
    say(byId("status"), "");
  } catch (problem) {
    say(byId("status"), problem.message, true);
  }
  buttons.forEach((b) => { b.disabled = false; });
});
byId("new-chat").addEventListener("click", clearChat);

setUpOwnKey();
loadOrders();
