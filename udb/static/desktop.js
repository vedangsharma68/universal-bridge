"use strict";

const pairRows = new Map();
const peerRows = new Map();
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

function validPeer(peer) {
  if (!peer || typeof peer.id !== "string" || !peer.id || typeof peer.name !== "string") return false;
  if (typeof peer.address !== "string" || !Number.isInteger(peer.port) || peer.port < 1 || peer.port > 65535) return false;
  const octets = peer.address.split(".");
  return octets.length === 4 && octets.every(octet => {
    const value = Number(octet);
    return Number.isInteger(value) && value >= 0 && value <= 255 && String(value) === octet;
  });
}

function showPeers(discovery) {
  const active = discovery?.status === "active";
  const peers = active && Array.isArray(discovery.peers) ? discovery.peers.filter(validPeer) : [];
  removeStale(peerRows, new Set(peers.map(peer => peer.id)));
  for (const peer of peers) {
    let item = peerRows.get(peer.id);
    if (!item) {
      item = row("", "");
      item.link = node("a", "button", "Connect");
      item.link.target = "_blank";
      item.link.rel = "noopener noreferrer";
      item.actions.append(item.link);
      byId("peers").append(item.element);
      peerRows.set(peer.id, item);
    }
    const authority = peer.address + ":" + peer.port;
    setText(item.heading, peer.name);
    setText(item.meta, authority);
    item.link.href = "http://" + authority + "/#nearby";
    item.link.setAttribute("aria-label", "Connect to " + peer.name + " in a new tab");
  }
  let note = peers.length ? "Connect to a receiver to send it files." : "No receivers found on this network yet.";
  if (!active) {
    note = discovery?.status === "disabled"
      ? "Discovery is turned off. Use the pairing link or QR code to connect."
      : "Discovery is unavailable. Use the pairing link or QR code to connect.";
  }
  setText(byId("nearby-note"), note);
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
    showPeers(state.discovery);
    showPairs(state.pairs);
    showFiles(state.files);
    connection("Listening", true);
  } catch {
    showPeers(null);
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
