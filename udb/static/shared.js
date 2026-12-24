"use strict";

const byId = id => document.getElementById(id);

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function button(label, action, secondary = false) {
  const element = node("button", secondary ? "secondary" : "", label);
  element.type = "button";
  element.addEventListener("click", action);
  return element;
}

function setText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function connection(label, online = false) {
  const element = byId("connection");
  setText(element, label);
  element.classList.toggle("online", online);
}

function sizeLabel(bytes) {
  const units = ["B", "KiB", "MiB", "GiB"];
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i++;
  }
  return n.toLocaleString(undefined, { maximumFractionDigits: 1 }) + " " + units[i];
}

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function api(path, { method = "GET", body, token } = {}) {
  const headers = { "x-udb-client": "1" };
  if (token) headers.Authorization = "Bearer " + token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(path, {
      method, headers, cache: "no-store", body: JSON.stringify(body), signal: controller.signal
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new ApiError(data.detail || "Request failed (" + response.status + ").", response.status);
    }
    if (response.status !== 204) return await response.json();
  } catch (error) {
    if (controller.signal.aborted) throw new Error("The bridge did not respond. Check your Wi-Fi and try again.");
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}

function row(title, subtitle, code = false) {
  const element = node("div", "row");
  const body = node("div", "row-body");
  const heading = node("div", code ? "code" : "filename", title);
  const meta = node("div", "meta", subtitle);
  const actions = node("div", "actions");
  body.append(heading, meta);
  element.append(body, actions);
  return { element, body, heading, meta, actions };
}
