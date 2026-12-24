"use strict";

const pairRows = new Map();
const fileRows = new Map();
const statuses = {
  pending: "Awaiting approval", approved: "Approved · Waiting for sender",
  uploading: "Receiving", rejected: "Declined", failed: "Transfer interrupted",
  ready: "Verified"
};

function decisionButtons(target, path) {
  async function decide(approved) {
    for (const control of target.children) control.disabled = true;
    byId("action-error").textContent = "";
    try {
      await api(path, { method: "POST", body: { approved } });
    } catch (error) {
      byId("action-error").textContent = error.message;
    } finally {
      for (const control of target.children) control.disabled = false;
      refresh();
    }
  }
  target.append(button("Approve", () => decide(true)), button("Decline", () => decide(false), true));
}

function removeStale(rows, keys) {
  for (const [key, item] of rows) {
    if (!keys.has(key)) {
      item.element.remove();
      rows.delete(key);
    }
  }
}

function showPairs(keys) {
  removeStale(pairRows, new Set(keys));
  for (const key of keys) {
    if (pairRows.has(key)) continue;
    const item = row(key.slice(0, 6).toUpperCase(), "Device code", true);
    decisionButtons(item.actions, "/api/desktop/pair/" + encodeURIComponent(key));
    byId("pairs").append(item.element);
    pairRows.set(key, item);
  }
  byId("requests").hidden = !keys.length;
}

function showFiles(files) {
  removeStale(fileRows, new Set(files.map(file => file.id)));
  for (const file of files) {
    let item = fileRows.get(file.id);
    if (!item) {
      item = row(file.name, "");
      fileRows.set(file.id, item);
      byId("files").prepend(item.element);
    }
    let status = statuses[file.status] || file.status;
    if (file.status === "uploading" && file.size > 0 && Number.isFinite(file.bytes_received)) {
      status += " " + Math.floor(100 * file.bytes_received / file.size) + "%";
    }
    setText(item.meta, sizeLabel(file.size) + " · " + status);
    if (item.status === file.status) continue;
    item.status = file.status;
    item.actions.replaceChildren();
    if (file.status === "pending") {
      decisionButtons(item.actions, "/api/desktop/files/" + encodeURIComponent(file.id));
    } else if (file.status === "ready") {
      const link = node("a", "button", "Download");
      link.href = "/download/" + encodeURIComponent(file.id);
      link.download = file.name;
      link.setAttribute("aria-label", "Download " + file.name);
      item.actions.append(link);
      const detail = node("details", "digest");
      detail.append(node("summary", "", "SHA-256 checksum"), node("code", "", file.sha256));
      item.body.append(detail);
    }
  }
  byId("empty").hidden = files.length > 0;
}

let pollTimer;
let refreshing = false;
let queued = false;
async function refresh() {
  clearTimeout(pollTimer);
  if (refreshing) {
    queued = true;
    return;
  }
  refreshing = true;
  try {
    const state = await api("/api/desktop/state");
    const changed = byId("invite").value !== state.url;
    byId("invite").value = state.url;
    byId("copy").disabled = false;
    if (changed) {
      const localOnly = new URL(state.url).hostname === "127.0.0.1";
      byId("copy-note").textContent = localOnly ? "Restart with your Wi-Fi IP address to connect a phone." : "";
    }
    const qr = byId("qr");
    if (qr.getAttribute("src") !== state.qr) qr.src = state.qr;
    qr.hidden = false;
    showPairs(state.pairs);
    showFiles(state.files);
    connection("Listening", true);
  } catch {
    connection("Reconnecting…");
  } finally {
    refreshing = false;
    pollTimer = setTimeout(refresh, queued ? 0 : 1200);
    queued = false;
  }
}

byId("copy").addEventListener("click", async () => {
  const input = byId("invite");
  try {
    await navigator.clipboard.writeText(input.value);
    byId("copy-note").textContent = "Pairing link copied.";
  } catch {
    input.focus();
    input.select();
    byId("copy-note").textContent = "Copy the selected pairing link.";
  }
});
window.addEventListener("pageshow", refresh);
