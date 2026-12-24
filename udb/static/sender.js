"use strict";

let invite = location.hash.slice(1);
const nearby = invite === "nearby";
if (location.hash && !nearby) history.replaceState(null, "", location.pathname + location.search);
window.addEventListener("hashchange", () => {
  if (location.hash) location.reload();
});
let token = "";
let paired = false;
let socket;
let live = false;
let reconnectTimer;
let watchdog;
let reconnectDelay = 500;
let offersById = new Map();
let uploading = false;
let selected = [];
const transfers = [];

function pairMessage(message, label) {
  connection(label);
  byId("pair-panel").hidden = false;
  byId("choose-panel").hidden = true;
  byId("pair-note").textContent = message;
  byId("code").hidden = true;
}

async function redeem() {
  if (!nearby && !invite) {
    pairMessage("Scan the QR code on the desktop receiver, or open its pairing link.", "Unpaired");
    return;
  }
  byId("retry-pair").hidden = true;
  try {
    const result = nearby
      ? await api("/api/pair/nearby", { method: "POST" })
      : await api("/api/pair", { method: "POST", body: { token: invite } });
    invite = "";
    token = result.token;
    pairMessage("Compare this code with the desktop receiver, then approve the matching request there.", "Awaiting approval");
    byId("code").textContent = result.code.toUpperCase();
    byId("code").hidden = false;
    connectUpdates();
  } catch (error) {
    const stale = !nearby && error.status === 403;
    pairMessage(stale ? "This link has expired or was already used. Scan the current code on the desktop receiver." : error.message, "Unpaired");
    byId("retry-pair").hidden = stale;
  }
}
byId("retry-pair").addEventListener("click", redeem);
window.addEventListener("hashchange", () => { if (location.hash) location.reload(); });

function endSession(message) {
  token = "";
  paired = false;
  stopUpdates();
  pairMessage(message, "Unpaired");
  for (const item of transfers) {
    if (item.file) {
      item.file = null;
      display(item, "Session ended");
    }
  }
}

function display(item, status, percent) {
  setText(item.view.meta, sizeLabel(item.size) + " · " + status);
  if (percent === undefined) {
    item.progress.hidden = true;
  } else {
    item.progress.value = percent;
    item.progress.hidden = false;
  }
  item.retry.hidden = !(item.error && item.file);
}

function addTransfer(file, offer) {
  const view = row(file.name, "");
  const item = { file, size: file.size, id: offer.id, view, status: offer.status, error: "", digest: "" };
  item.progress = node("progress");
  item.progress.max = 100;
  item.progress.setAttribute("aria-label", "Progress for " + file.name);
  item.retry = button("Retry", () => {
    item.error = "";
    applyOffer(item, offersById.get(item.id));
    sendNext();
  }, true);
  view.actions.append(item.retry);
  view.body.append(item.progress);
  byId("files").append(view.element);
  transfers.push(item);
  display(item, "Awaiting desktop approval");
  applyOffer(item, offersById.get(item.id));
}

byId("choose").addEventListener("click", () => byId("picker").click());
byId("picker").addEventListener("change", () => {
  selected = Array.from(byId("picker").files);
  byId("picker").value = "";
  const oversized = selected.reduce((total, file) => total + file.size, 0) > 1024 ** 3;
  const invalid = oversized || selected.length > 20;
  byId("offer-error").textContent = invalid ? "Choose up to 20 files totaling 1 GiB or less." : "";
  if (invalid) selected = [];
  byId("selection").replaceChildren(...selected.map(file => node("li", "", file.name + " · " + sizeLabel(file.size))));
  byId("selection").hidden = byId("offer").hidden = !selected.length;
});

byId("offer").addEventListener("click", async () => {
  if (!paired || !selected.length) return;
  byId("offer").disabled = byId("choose").disabled = true;
  byId("offer-error").textContent = "";
  try {
    const files = selected.map(file => ({ name: file.name, size: file.size }));
    const offers = await api("/api/offers", { method: "POST", body: { files }, token });
    offers.forEach((offer, index) => addTransfer(selected[index], offer));
    selected = [];
    byId("selection").replaceChildren();
    byId("selection").hidden = byId("offer").hidden = true;
    byId("transfer-panel").hidden = false;
    sendNext();
  } catch (error) {
    byId("offer-error").textContent = error.message;
  } finally {
    byId("offer").disabled = byId("choose").disabled = false;
  }
});

async function hashFile(item, file) {
  const hash = sha256.create();
  const chunkSize = 1024 * 1024;
  display(item, "Checking file", 0);
  for (let offset = 0; offset < file.size; offset += chunkSize) {
    if (!token) throw new Error("Session ended.");
    const chunk = file.slice(offset, offset + chunkSize);
    hash.update(await chunk.arrayBuffer());
    const percent = Math.floor(100 * (offset + chunk.size) / file.size);
    display(item, "Checking file · " + percent + "%", percent);
  }
  return hash.hex();
}

function putFile(item, file) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("PUT", "/api/offers/" + encodeURIComponent(item.id) + "/content");
    request.setRequestHeader("Authorization", "Bearer " + token);
    request.setRequestHeader("x-udb-client", "1");
    request.setRequestHeader("x-content-sha256", item.digest);
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.responseType = "json";
    request.upload.onprogress = event => {
      if (!event.lengthComputable || !token) return;
      const percent = event.total ? Math.floor(100 * event.loaded / event.total) : 100;
      display(item, percent === 100 ? "Verifying on desktop" : "Sending · " + percent + "%", percent);
    };
    request.onload = () => {
      if (request.status === 200 && request.response?.status === "ready" && request.response.sha256 === item.digest) {
        resolve();
      } else {
        reject(new ApiError(request.response?.detail || "Transfer could not be verified.", request.status));
      }
    };
    request.onerror = request.onabort = () => reject(new Error("Transfer interrupted. Check your Wi-Fi and retry."));
    display(item, "Sending", 0);
    request.send(file);
  });
}

async function sendNext() {
  if (uploading || !paired || !live) return;
  const item = transfers.find(entry =>
    ["approved", "failed"].includes(entry.status) && !entry.error && entry.file
  );
  if (!item) return;
  uploading = true;
  item.status = "sending";
  try {
    const file = item.file;
    if (!item.digest) item.digest = await hashFile(item, file);
    if (!token) throw new Error("Session ended.");
    await putFile(item, file);
    item.status = "ready";
    item.file = null;
    display(item, "Verified on desktop");
  } catch (error) {
    if (token && item.file) {
      item.error = error.message;
      item.status = "interrupted";
      applyOffer(item, offersById.get(item.id));
      if (item.file) display(item, item.error);
    }
  } finally {
    uploading = false;
    sendNext();
  }
}

function applyOffer(item, offer) {
  if (!offer || !item.file) return;
  if (offer.status === "ready") {
    if (!item.digest || offer.sha256 !== item.digest) {
      item.file = null;
      item.status = "failed";
      display(item, "Transfer could not be verified");
      return;
    }
    item.file = null;
    item.status = "ready";
    display(item, "Verified on desktop");
  } else if (offer.status === "rejected") {
    item.file = null;
    item.status = "rejected";
    display(item, "Declined on desktop");
  } else if (item.status !== "sending") {
    item.status = offer.status;
    const status = {
      pending: "Awaiting desktop approval",
      approved: "Approved · Queued",
      uploading: "Receiving on desktop",
      failed: "Ready to retry"
    };
    display(item, item.error || status[offer.status]);
  }
}

function stopUpdates() {
  clearTimeout(reconnectTimer);
  clearTimeout(watchdog);
  const previous = socket;
  socket = undefined;
  live = false;
  previous?.close();
}

function connectUpdates() {
  if (!token || socket) return;
  clearTimeout(reconnectTimer);
  const url = new URL("/api/updates", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const current = new WebSocket(url);
  socket = current;

  function resetWatchdog() {
    clearTimeout(watchdog);
    watchdog = setTimeout(() => {
      if (socket !== current) return;
      stopUpdates();
      retryUpdates();
    }, 40000);
  }

  resetWatchdog();
  current.addEventListener("open", () => {
    if (socket === current) current.send(token);
  });
  current.addEventListener("message", event => {
    if (socket !== current) return;
    resetWatchdog();
    const update = JSON.parse(event.data);
    if (update.type !== "state") return;
    if (update.status === "rejected") {
      endSession("The desktop declined pairing. Scan its current QR code to try again.");
      return;
    }
    reconnectDelay = 500;
    live = true;
    paired = update.status === "approved";
    connection(paired ? "Paired" : "Awaiting approval", paired);
    if (!paired) return;
    byId("pair-panel").hidden = true;
    byId("choose-panel").hidden = false;
    offersById = new Map(update.files.map(offer => [offer.id, offer]));
    transfers.forEach(item => applyOffer(item, offersById.get(item.id)));
    sendNext();
  });
  current.addEventListener("close", event => {
    if (socket !== current) return;
    stopUpdates();
    if (event.code === 4401 || event.code === 4403) {
      endSession("Your session has ended. Scan the current QR code on the desktop receiver.");
    } else {
      retryUpdates();
    }
  });
}

function retryUpdates() {
  if (!token) return;
  connection("Reconnecting…");
  reconnectTimer = setTimeout(connectUpdates, reconnectDelay + Math.random() * 250);
  reconnectDelay = Math.min(reconnectDelay * 2, 10000);
}

function reconnectIfStale() {
  if (!live) {
    stopUpdates();
    connectUpdates();
  }
}

window.addEventListener("online", reconnectIfStale);
window.addEventListener("pagehide", stopUpdates);
window.addEventListener("pageshow", reconnectIfStale);
if (nearby) {
  pairMessage("Request pairing with the receiver at " + location.host + ". Compare a code on both devices.", "Unpaired");
  byId("retry-pair").textContent = "Request pairing";
  byId("retry-pair").hidden = false;
} else {
  redeem();
}
