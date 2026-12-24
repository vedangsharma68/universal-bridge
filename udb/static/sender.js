"use strict";

let invite = location.hash.slice(1);
const nearby = invite === "nearby";
if (location.hash && !nearby) history.replaceState(null, "", location.pathname + location.search);
window.addEventListener("hashchange", () => {
  if (location.hash) location.reload();
});
let token = "";
let paired = false;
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

async function requestPair() {
  if (!nearby && !invite) {
    pairMessage("Scan the QR code on the desktop receiver, or open its pairing link.", "Unpaired");
    return;
  }
  byId("retry-pair").hidden = true;
  pairMessage("Requesting desktop approval…", "Connecting");
  try {
    const result = nearby
      ? await api("/api/pair/nearby", { method: "POST" })
      : await api("/api/pair", { method: "POST", body: { token: invite } });
    invite = "";
    token = result.token;
    pairMessage("Compare this code with the desktop receiver, then approve the matching request there.", "Awaiting approval");
    byId("code").textContent = result.code.toUpperCase();
    byId("code").hidden = false;
    poll();
  } catch (error) {
    const stale = !nearby && error.status === 403;
    pairMessage(stale ? "This link has expired or was already used. Scan the current code on the desktop receiver." : error.message, "Unpaired");
    byId("retry-pair").hidden = stale;
  }
}
byId("retry-pair").addEventListener("click", requestPair);

function endSession(message) {
  token = "";
  paired = false;
  const nextStep = nearby ? " Request pairing again to reconnect." : " Scan the current QR code on the desktop receiver.";
  pairMessage(message + nextStep, "Unpaired");
  byId("retry-pair").hidden = !nearby;
  for (const item of transfers) {
    if (item.file) {
      item.status = "ended";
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
    item.status = "pending";
    display(item, "Checking transfer…");
    poll();
  }, true);
  view.actions.append(item.retry);
  view.body.append(item.progress);
  byId("files").append(view.element);
  transfers.push(item);
  display(item, "Awaiting desktop approval");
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
  const sessionToken = token;
  const batch = selected;
  byId("offer").disabled = byId("choose").disabled = true;
  byId("offer-error").textContent = "";
  try {
    const files = batch.map(file => ({ name: file.name, size: file.size }));
    const offers = await api("/api/offers", { method: "POST", body: { files }, token: sessionToken });
    if (token !== sessionToken) return;
    offers.forEach((offer, index) => addTransfer(batch[index], offer));
    selected = [];
    byId("selection").replaceChildren();
    byId("selection").hidden = byId("offer").hidden = true;
    byId("transfer-panel").hidden = false;
    poll();
  } catch (error) {
    if (token === sessionToken) byId("offer-error").textContent = error.message;
  } finally {
    byId("offer").disabled = byId("choose").disabled = false;
  }
});

async function hashFile(item, file) {
  const hash = sha256.create();
  const chunkSize = 1024 * 1024;
  display(item, "Checking file", 0);
  for (let offset = 0; offset < file.size; offset += chunkSize) {
    const chunk = file.slice(offset, offset + chunkSize);
    const buffer = await chunk.arrayBuffer();
    if (!item.file) throw new Error("Session ended.");
    hash.update(buffer);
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
      if (!event.lengthComputable || !item.file) return;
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
  if (uploading || !paired) return;
  const item = transfers.find(entry => entry.status === "approved" && !entry.error && entry.file);
  if (!item) return;
  uploading = true;
  item.status = "sending";
  try {
    const file = item.file;
    if (!item.digest) item.digest = await hashFile(item, file);
    if (!item.file) throw new Error("Session ended.");
    await putFile(item, file);
    item.status = "ready";
    item.file = null;
    display(item, "Verified on desktop");
  } catch (error) {
    if (item.file) {
      item.error = error.message;
      item.status = "check";
      display(item, item.error);
    }
  } finally {
    uploading = false;
    sendNext();
  }
}

async function syncOffer(item) {
  const offer = await api("/api/offers/" + encodeURIComponent(item.id), { token });
  if (!item.file) return;
  item.status = offer.status;
  if (offer.status === "ready" || offer.status === "rejected") {
    item.file = null;
    item.error = "";
    display(item, offer.status === "ready" ? "Verified on desktop" : "Declined on desktop");
  } else if (offer.status === "failed" || offer.status === "approved") {
    item.status = "approved";
    display(item, item.error || "Approved · Queued");
  } else if (offer.status === "uploading") {
    display(item, "Receiving on desktop");
  }
}

let polling = false;
let pollTimer;
async function poll() {
  clearTimeout(pollTimer);
  if (!token || polling) return;
  polling = true;
  let delay = 1200;
  try {
    const session = await api("/api/session", { token });
    if (session.status === "rejected") {
      endSession("The desktop declined pairing.");
      return;
    }
    if (session.status === "approved") {
      paired = true;
      byId("pair-panel").hidden = true;
      byId("choose-panel").hidden = false;
      const pending = transfers.filter(item => ["pending", "check", "uploading"].includes(item.status));
      for (let offset = 0; offset < pending.length; offset += 4) {
        await Promise.all(pending.slice(offset, offset + 4).map(syncOffer));
      }
      connection("Paired", true);
      sendNext();
    } else {
      connection("Awaiting approval");
    }
  } catch (error) {
    if (error.status === 401) {
      endSession("Your session has ended.");
    } else {
      connection("Reconnecting…");
      delay = 2500;
    }
  } finally {
    polling = false;
    if (token) pollTimer = setTimeout(poll, delay);
  }
}

window.addEventListener("pageshow", () => { if (token) poll(); });
if (nearby) {
  pairMessage("Request pairing with the receiver at " + location.host + ". You’ll compare a code on both devices.", "Unpaired");
  byId("retry-pair").textContent = "Request pairing";
  byId("retry-pair").hidden = false;
} else {
  requestPair();
}
