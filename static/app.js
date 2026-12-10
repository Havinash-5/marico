"use strict";

const available = document.getElementById("desk-available");
const list = document.getElementById("transfers");
const status = document.getElementById("desk-status");
let busy = false;
let key;

async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The sales desk request failed.");
  return data;
}

function notice(message = "") {
  status.textContent = message;
  status.hidden = !message;
}

async function join(callId, button) {
  button.disabled = true;
  try {
    await request("/api/calls/" + callId, {action: "join"});
    location.assign("/?transfer=" + encodeURIComponent(callId));
  } catch (error) {
    notice(error.message);
    button.disabled = false;
  }
}

async function refresh() {
  if (busy) return;
  busy = true;
  try {
    if (available.checked) await request("/api/desk", {available: true});
    const overview = await request("/api/overview");
    const results = overview.records.filter((record) =>
      ["live_transfer", "human_escalation", "sales_request"].includes(record.kind));
    const next = JSON.stringify(results);
    if (key === next) return;
    key = next;
    list.replaceChildren();
    for (const record of results) {
      const retailer = overview.retailers.find((item) => item.id === record.retailer);
      const row = document.createElement("div");
      row.className = "record";
      const details = document.createElement("details");
      const label = document.createElement("summary");
      label.textContent = (retailer?.name || record.retailer) + " · " + record.kind.replaceAll("_", " ") +
        " · " + record.status;
      const context = document.createElement("pre");
      context.textContent = JSON.stringify(record.details, null, 2);
      details.append(label, context);
      row.append(details);
      if (record.kind === "live_transfer" && record.status === "waiting") {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "Join call";
        button.addEventListener("click", () => join(record.details.call_id, button));
        row.append(button);
      }
      list.append(row);
    }
    if (!results.length) list.textContent = "No transfers are waiting.";
  } catch (error) {
    notice(error.message);
  } finally {
    busy = false;
  }
}

available.addEventListener("change", async () => {
  try {
    await request("/api/desk", {available: available.checked});
    notice();
    refresh();
  } catch (error) {
    notice(error.message);
  }
});
refresh();
setInterval(refresh, 3000);
