// Settings (Module 3.15): the cameras and their health (moved here from the Live page in
// 3.17: the details are folded away); alert settings drawn from the server's list of fields
// (a setting added on the server appears here by itself), edited as a draft and saved
// together; users (admin), moved here from the dashboard. Helpers in common.js.
"use strict";

const T = { me: null, info: null, draft: {}, errors: {} };
const isAdmin = () => T.me && T.me.roles.includes("admin");

async function start() {
  T.me = await api("/api/v1/auth/me");
  $("settings-save").addEventListener("click", () => saveAlerts().catch(showSaveError));
  $("settings-discard").addEventListener("click", () => { T.draft = { ...T.info.values }; T.errors = {}; renderAlerts(); });
  armed($("alerts-reset"), resetAlerts);
  window.addEventListener("beforeunload", (e) => { if (changedKeys().length) e.preventDefault(); });
  if (isAdmin()) {
    $("users").classList.remove("hidden");
    $("user-form").addEventListener("submit", addUser);
    await loadUsers();
  }
  loadCameraHealth().catch((e) => { if (e.message !== "signed out") $("camera-health").replaceChildren(el("p", { class: "alert", text: e.message })); });
  await loadAlerts();
}

// ------------------------------------------------------------------ cameras (3.17)

const CAMERA_WORDS = {
  connected: ["ok", "On"], starting: ["warn", "Starting"], reconnecting: ["warn", "Reconnecting"],
  offline: ["bad", "No picture"], failed: ["bad", "No picture"], stopped: ["", "Off"],
};

async function loadCameraHealth() {
  const cameras = await api("/api/v1/cameras");
  const rows = await Promise.all(cameras.map(async (c) => {
    const q = `?pipeline_id=${encodeURIComponent(c.pipeline_id)}&limit=1`;
    const [latest] = await api(`/api/v1/cameras/${encodeURIComponent(c.camera_id)}/health${q}`).catch(() => []);
    const [kind, word] = !c.pipeline_linked ? ["bad", "Camera system not connected"]
      : CAMERA_WORDS[c.camera_status] || ["", c.camera_status ? c.camera_status.replace("_", " ") : "Unknown"];
    const facts = [
      ["Camera system", c.pipeline_linked ? `connected (${c.pipeline_id})` : `not connected (${c.pipeline_id})`],
      ["Camera id", c.camera_id],
      ["Processing", latest && latest.fps != null ? `${latest.fps.toFixed(1)} frames/s` : "–"],
      ["Delay", latest && latest.latency_ms != null ? `${Math.round(latest.latency_ms)} ms per frame` : "–"],
      ["Last update", c.live_received_at ? new Date(c.live_received_at).toLocaleString([], { dateStyle: "short", timeStyle: "medium" }) : "–"],
    ];
    return el("div", {},
      el("div", { class: "head" }, el("strong", { text: c.name || c.camera_id }), el("span", { class: `pill ${kind}`, text: word })),
      el("details", {}, el("summary", { text: "Details" }),
        el("dl", { class: "facts" }, ...facts.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]))));
  }));
  $("camera-health").replaceChildren(...(rows.length ? rows : [el("p", { class: "muted", text: "No cameras yet." })]));
}

// ------------------------------------------------------------------ alerts

async function loadAlerts() {
  useInfo(await api("/api/v1/settings/alerts"));
}

function useInfo(info) {
  T.info = info;
  T.draft = { ...info.values };
  T.errors = {};
  $("alerts-view-only").classList.toggle("hidden", info.can_edit);
  $("alerts-reset").classList.toggle("hidden", !info.can_edit || info.changed.length === 0);
  updatedNote();
  renderAlerts();
}

function updatedNote() {
  const info = T.info;
  $("alerts-updated").textContent = info.updated_at
    ? `changed ${new Date(info.updated_at).toLocaleString([], { dateStyle: "short", timeStyle: "short" })} by ${info.updated_by || "?"}`
    : "defaults";
}

const changedKeys = () => (T.info ? Object.keys(T.draft).filter((k) => T.draft[k] !== T.info.values[k]) : []);

function show(field, value) {
  if (field.kind === "bool") return value ? "on" : "off";
  return `${value} ${field.unit || ""}`.trim();
}

function renderAlerts() {
  const { fields, defaults } = T.info;
  const groups = [];
  for (const f of fields) {
    let g = groups.find((x) => x.name === f.group);
    if (!g) groups.push(g = { name: f.group, fields: [] });
    g.fields.push(f);
  }
  const rows = groups.map((g) => {
    const row = el("div", { class: g.name === "General" ? "setting general" : "setting" });
    const toggle = g.fields.find((f) => f.kind === "bool");
    if (toggle && !T.draft[toggle.key] && g.name !== "General") row.classList.add("off");
    for (const f of g.fields) row.append(control(f, defaults[f.key]));
    return row;
  });
  $("alert-settings").replaceChildren(...rows);

  const count = changedKeys().length;
  $("save-bar").classList.toggle("hidden", count === 0);
  $("save-count").textContent = `${count} unsaved change${count === 1 ? "" : "s"}`;
  $("save-error").textContent = Object.values(T.errors).join("; ");
}

function control(f, fallback) {
  const id = `set-${f.key}`;
  const value = T.draft[f.key];
  const wrap = el("div", { class: `control ${f.kind}` });
  let input;
  if (f.kind === "bool") {
    input = el("input", { type: "checkbox", id, role: "switch" });
    input.checked = !!value;
    input.addEventListener("change", () => { T.draft[f.key] = input.checked; delete T.errors[f.key]; renderAlerts(); focusAgain(id); });
    wrap.append(el("label", { class: "switch", for: id }, input, el("span", { class: "track", "aria-hidden": "true" }),
      el("span", { class: "name" }, el("strong", { text: f.label }), ...(f.help ? [el("small", { class: "muted", text: f.help })] : []))));
  } else {
    input = el("input", { type: "number", id, min: String(f.min), max: String(f.max), step: String(f.step || "any"), inputmode: "decimal" });
    input.value = String(value);
    input.addEventListener("change", () => {
      const n = Number(input.value);
      if (input.value === "" || Number.isNaN(n) || n < f.min || n > f.max) T.errors[f.key] = `Between ${f.min} and ${f.max} ${f.unit || ""}`.trim();
      else { delete T.errors[f.key]; T.draft[f.key] = n; }
      renderAlerts();
      focusAgain(id);
    });
    wrap.append(el("label", { for: id, class: "name", text: f.label }), input, el("span", { class: "unit", text: f.unit || "" }));
    if (f.help) wrap.append(el("small", { class: "muted help", text: f.help }));
  }
  input.disabled = !T.info.can_edit;
  if (T.errors[f.key]) {
    input.setAttribute("aria-invalid", "true");
    wrap.append(el("small", { class: "alert", text: T.errors[f.key] }));
  }
  if (value !== fallback) {
    const reset = el("button", { type: "button", class: "link small", text: `default ${show(f, fallback)}`, title: "Use the default" });
    reset.disabled = !T.info.can_edit;
    reset.addEventListener("click", () => { T.draft[f.key] = fallback; delete T.errors[f.key]; renderAlerts(); });
    wrap.append(reset);
  }
  return wrap;
}

/** Re-rendering replaces the inputs: keep the keyboard where it was. */
function focusAgain(id) {
  const node = document.getElementById(id);
  if (node) node.focus({ preventScroll: true });
}

async function saveAlerts() {
  if (Object.keys(T.errors).length) return;
  const changes = Object.fromEntries(changedKeys().map((k) => [k, T.draft[k]]));
  $("settings-save").disabled = true;
  try {
    const response = await fetch("/api/v1/settings/alerts", {
      method: "PUT", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes),
    });
    const body = await response.json();
    if (response.status === 422) {
      T.errors = body.error.fields || {};
      renderAlerts();
      return;
    }
    if (!response.ok) throw new Error(body.error ? body.error.message : String(response.status));
    useInfo(body);
    flash("Saved");
  } finally {
    $("settings-save").disabled = false;
  }
}

async function resetAlerts() {
  useInfo(await api("/api/v1/settings/alerts", { method: "DELETE" }));
  flash("Back to the defaults");
}

function flash(text) {
  const note = $("alerts-updated");
  note.textContent = `${text} ✓`;
  note.classList.add("ok-text");
  setTimeout(() => { note.classList.remove("ok-text"); updatedNote(); }, 2500);
}

function showSaveError(e) {
  if (e.message !== "signed out") $("save-error").textContent = e.message;
}

/** A button that asks once more, in place, instead of a dialog. */
function armed(button, action) {
  const text = button.textContent;
  let timer = null;
  button.addEventListener("click", async () => {
    if (!timer) {
      button.textContent = button.dataset.confirm;
      timer = setTimeout(() => { button.textContent = text; timer = null; }, 4000);
      return;
    }
    clearTimeout(timer);
    timer = null;
    button.textContent = text;
    try { await action(); } catch (e) { showSaveError(e); }
  });
}

// ------------------------------------------------------------------ users (admin)

async function loadUsers() {
  const users = await api("/api/v1/users");
  const body = $("users-list");
  body.replaceChildren();
  for (const u of users) {
    const remove = el("button", { type: "button", text: "Remove" });
    remove.disabled = u.user_name === T.me.user_name;
    remove.addEventListener("click", async () => {
      if (!confirm(`Remove ${u.user_name}?`)) return;
      try { await api(`/api/v1/users/${encodeURIComponent(u.user_name)}`, { method: "DELETE" }); await loadUsers(); }
      catch (e) { $("users-error").textContent = e.message; }
    });
    body.append(el("tr", {},
      el("td", { text: u.user_name }), el("td", { text: u.roles.join(", ") }),
      el("td", { text: u.branches.join(", ") || "–" }), el("td", {}, remove)));
  }
}

async function addUser(event) {
  event.preventDefault();
  $("users-error").textContent = "";
  const branches = $("u-branches").value.split(",").map((b) => b.trim()).filter(Boolean);
  try {
    await api("/api/v1/users", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_name: $("u-name").value.trim(), password: $("u-password").value, role: $("u-role").value, branches }),
    });
    $("user-form").reset();
    await loadUsers();
  } catch (e) {
    $("users-error").textContent = e.message;
  }
}

start().catch((e) => { if (e.message !== "signed out") $("save-error").textContent = `Error: ${e.message}`; });
