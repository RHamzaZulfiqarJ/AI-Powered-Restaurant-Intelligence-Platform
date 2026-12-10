// Restaurant monitor (Modules 3.13, 3.14). Helpers in common.js.
//
// Data: the public API (/api/v1, signed in) for the starting state, history and health;
// SignalR (/hubs/live) for live states the moment the pipeline sends them. Timers tick
// in the page between messages; every message corrects them. Everything from the
// server is inserted as text (never as HTML).
"use strict";

// ------------------------------------------------------------------ constants

const STATES = {
  empty: { icon: "○", text: "Empty" },
  occupied: { icon: "●", text: "Occupied" },
  away: { icon: "◐", text: "Away" },
  needs_cleaning: { icon: "✱", text: "Needs cleaning" },
  unknown: { icon: "?", text: "Unknown" },
  needs_verification: { icon: "!", text: "Check" },
};
const IN_USE = new Set(["occupied", "away"]);
const HISTORY_MS = 60_000;
const HEALTH_MS = 15_000;
const SNAPSHOT_MS = 60_000;
const POLL_MS = 5_000; // while the live connection is down
const ALERTS_MS = 30_000; // alerts also come live; this catches anything missed

const S = {
  me: null,
  cameras: [],          // from /api/v1/cameras
  current: null,        // key "pipeline/camera"
  live: new Map(),      // key -> { camera, receivedAt (performance.now()) }
  layouts: new Map(),   // key -> layout from /api/v1/tables
  linked: new Map(),    // pipeline -> bool
  hubUp: false,
  alerts: new Map(),     // id -> active alert (Module 3.14)
};

const key = (pipeline, camera) => `${pipeline}/${camera}`;

function currentCamera() {
  return S.cameras.find((c) => key(c.pipeline_id, c.camera_id) === S.current) || null;
}

function cameraQuery(camera) {
  return `camera_id=${encodeURIComponent(camera.camera_id)}&pipeline_id=${encodeURIComponent(camera.pipeline_id)}`;
}

function elapsed(entry) {
  return entry ? (performance.now() - entry.receivedAt) / 1000 : 0;
}

// ------------------------------------------------------------------ start

async function start() {
  S.me = await api("/api/v1/auth/me");
  $("who").textContent = `${S.me.user_name} · ${S.me.roles.join(", ")}`;
  if (S.me.roles.includes("admin")) $("users-button").classList.remove("hidden");
  $("signout").addEventListener("click", signOut);
  $("users-button").addEventListener("click", openUsers);
  $("users-close").addEventListener("click", () => $("users").classList.add("hidden"));
  $("user-form").addEventListener("submit", addUser);
  renderLegend();

  await loadCameras();
  await loadLive();
  await loadAlerts().catch(() => {});
  connectHub();
  setInterval(tick, 1000);
  setInterval(() => loadHistory().catch(() => {}), HISTORY_MS);
  setInterval(() => loadHealth().catch(() => {}), HEALTH_MS);
  setInterval(refreshSnapshot, SNAPSHOT_MS);
  setInterval(() => { if (!S.hubUp) loadLive().catch(() => {}); }, POLL_MS);
  setInterval(() => loadAlerts().catch(() => {}), ALERTS_MS);
}

async function signOut() {
  try { await api("/api/v1/auth/logout", { method: "POST" }); } finally { location.href = "/login.html"; }
}

async function loadCameras() {
  S.cameras = await api("/api/v1/cameras");
  for (const c of S.cameras) S.linked.set(c.pipeline_id, c.pipeline_linked);
  const remembered = recall("camera");
  const keys = S.cameras.map((c) => key(c.pipeline_id, c.camera_id));
  S.current = keys.includes(S.current) ? S.current : keys.includes(remembered) ? remembered : keys[0] || null;
  renderTabs();
  await selectCamera(S.current);
}

async function loadLive() {
  const live = await api("/api/v1/live");
  const now = performance.now();
  for (const camera of live.cameras) {
    const age = (Date.now() - Date.parse(camera.received_at)) / 1000;
    S.live.set(key(camera.pipeline_id, camera.camera_id), { camera, receivedAt: now - Math.max(0, age) * 1000 });
  }
  renderLive();
}

async function selectCamera(k) {
  S.current = k;
  if (k) remember("camera", k);
  renderTabs();
  const camera = currentCamera();
  $("no-cameras").hidden = S.cameras.length > 0;
  $("camera-view").classList.toggle("hidden", !camera);
  if (!camera) { renderLive(); return; }
  $("video-title").textContent = camera.name || camera.camera_id;
  renderVideo(camera);
  await loadLayout(camera);
  renderLive();
  loadHistory().catch(() => {});
  loadHealth().catch(() => {});
}

async function loadLayout(camera) {
  const layouts = await api(`/api/v1/tables?${cameraQuery(camera)}`);
  const layout = layouts.find((l) => l.pipeline_id === camera.pipeline_id) || null;
  S.layouts.set(key(camera.pipeline_id, camera.camera_id), layout);
}

// ------------------------------------------------------------------ live (SignalR)

function connectHub() {
  const hub = new signalR.HubConnectionBuilder()
    .withUrl("/hubs/live")
    .withAutomaticReconnect([0, 2000, 5000, 10000, 30000])
    .build();
  hub.on("live", (message) => {
    const k = key(message.pipeline_id, message.camera.camera_id);
    const before = S.live.get(k);
    S.live.set(k, { camera: message.camera, receivedAt: performance.now() });
    if (!S.cameras.some((c) => key(c.pipeline_id, c.camera_id) === k)) {
      loadCameras().catch(() => {}); // a camera seen for the first time
    } else if (k === S.current && before && before.camera.layout_hash !== message.camera.layout_hash) {
      const camera = currentCamera();
      if (camera) loadLayout(camera).then(renderLive).catch(() => {});
    }
    renderLive();
  });
  hub.on("alert", (alert) => {
    if (alert.active) S.alerts.set(alert.id, alert);
    else S.alerts.delete(alert.id);
    renderAlerts();
  });
  hub.on("pipeline", (message) => {
    S.linked.set(message.pipeline_id, message.linked);
    renderStatus();
  });
  hub.onreconnecting(() => { S.hubUp = false; renderStatus(); });
  hub.onreconnected(() => { S.hubUp = true; renderStatus(); loadLive().catch(() => {}); loadAlerts().catch(() => {}); });
  hub.onclose(() => { S.hubUp = false; renderStatus(); setTimeout(() => startHub(hub), 10_000); });
  startHub(hub);
}

async function startHub(hub) {
  try {
    await hub.start();
    S.hubUp = true;
  } catch {
    S.hubUp = false;
    setTimeout(() => startHub(hub), 10_000);
  }
  renderStatus();
}

// ------------------------------------------------------------------ rendering

function renderStatus() {
  const pill = $("connection");
  const pipelines = [...S.linked.entries()];
  const lost = pipelines.filter(([, linked]) => !linked).map(([id]) => id);
  pill.className = "pill " + (!S.hubUp ? "warn" : lost.length ? "bad" : "ok");
  pill.textContent = !S.hubUp ? "Reconnecting…" : lost.length ? `Pipeline lost: ${lost.join(", ")}` : "Live";
  $("s-pipelines").textContent = pipelines.length
    ? `${pipelines.length - lost.length} of ${pipelines.length} pipelines connected`
    : "";
}

function renderTabs() {
  const tabs = $("tabs");
  tabs.replaceChildren();
  tabs.classList.toggle("hidden", S.cameras.length < 2);
  for (const c of S.cameras) {
    const k = key(c.pipeline_id, c.camera_id);
    const button = el("button", { type: "button", "aria-selected": String(k === S.current), text: c.name || c.camera_id });
    button.addEventListener("click", () => selectCamera(k));
    tabs.append(button);
  }
}

function renderLive() {
  renderSummary();
  renderStatus();
  renderMap();
  renderCards();
}

/** Totals over every camera the user can see. */
function renderSummary() {
  let people = 0, count = 0, capacity = 0, tables = 0, inUse = 0, guests = 0, unknown = 0, cams = 0;
  for (const { camera } of S.live.values()) {
    if (camera.status !== "live") continue;
    cams += 1;
    people += camera.people ? camera.people.smoothed : 0;
    if (camera.capacity && camera.capacity.capacity) {
      capacity += camera.capacity.capacity;
      count += camera.capacity.count;
    }
    if (camera.totals) {
      tables += camera.totals.tables;
      inUse += camera.totals.in_use;
      guests += camera.totals.guests;
      unknown += camera.totals.unknown;
    }
  }
  $("s-people").textContent = cams ? String(people) : "–";
  $("s-people-sub").textContent = cams ? `${cams} camera${cams === 1 ? "" : "s"} live` : "no live camera";
  const percent = capacity ? Math.round((count / capacity) * 100) : null;
  $("s-capacity").textContent = percent == null ? "–" : `${percent} %`;
  $("s-meter-bar").style.width = `${Math.min(100, percent || 0)}%`;
  $("s-meter").className = "meter" + (percent >= 100 ? " full" : percent >= 90 ? " high" : "");
  $("s-meter").setAttribute("aria-label", percent == null ? "capacity unknown" : `${percent} percent of capacity`);
  $("s-inuse").textContent = cams ? String(inUse) : "–";
  $("s-inuse-sub").textContent = cams ? `of ${tables} tables` : "";
  $("s-free").textContent = cams ? String(Math.max(0, tables - inUse - unknown)) : "–";
  $("s-free-sub").textContent = unknown ? `${unknown} not visible` : "";
  $("s-guests").textContent = cams ? String(guests) : "–";
}

function renderVideo(camera) {
  const box = $("video");
  box.replaceChildren();
  const img = el("img", { alt: `Live video of ${camera.name || camera.camera_id}, faces blurred` });
  img.addEventListener("error", () => {
    box.replaceChildren(el("div", { class: "msg", text: "Video unavailable. The pipeline's video address may not be set, or the camera is offline." }));
  }, { once: true });
  img.src = `/video/${encodeURIComponent(camera.camera_id)}?pipeline_id=${encodeURIComponent(camera.pipeline_id)}`;
  box.append(img);
}

function refreshSnapshot() {
  const image = document.querySelector("#map image");
  const camera = currentCamera();
  if (image && camera) image.setAttribute("href", snapshotUrl(camera));
}

function snapshotUrl(camera) {
  return `/video/${encodeURIComponent(camera.camera_id)}/snapshot.jpg?pipeline_id=${encodeURIComponent(camera.pipeline_id)}&t=${Date.now()}`;
}

function liveTables() {
  const entry = S.live.get(S.current);
  const byId = new Map();
  if (entry && entry.camera.tables) for (const t of entry.camera.tables) byId.set(t.table, t);
  return { entry, byId };
}

/** The tables in the camera's picture, coloured by state. */
function renderMap() {
  const box = $("map");
  const camera = currentCamera();
  const layout = camera ? S.layouts.get(S.current) : null;
  box.replaceChildren();
  if (!layout || !layout.tables.length) {
    box.append(el("p", { class: "muted body", text: camera ? "No tables found yet: they are discovered automatically." : "" }));
    $("map-source").textContent = "";
    return;
  }
  $("map-source").textContent = layout.source === "automatic" ? "found automatically" : "drawn by hand";
  const ref = layout.reference || { width: 16, height: 9 };
  const h = ref.height / ref.width; // the picture's shape, width 1
  const root = svg("svg", { viewBox: `0 0 1 ${h}`, role: "img", "aria-label": "Table map in the camera's view" });
  const picture = svg("image", { x: 0, y: 0, width: 1, height: h, preserveAspectRatio: "none", opacity: "0.45" });
  picture.addEventListener("error", () => picture.remove(), { once: true });
  picture.setAttribute("href", snapshotUrl(camera));
  root.append(picture);
  const { byId } = liveTables();
  for (const table of layout.tables) {
    const live = byId.get(table.table_id);
    const state = live ? live.state : "unknown";
    const points = (table.polygon || []).map(([x, y]) => `${x},${y * h}`).join(" ");
    const shape = svg("polygon", { points, class: `table-shape st-${state}` });
    const title = svg("title");
    title.textContent = `${table.table_id}: ${(STATES[state] || STATES.unknown).text}`
      + (live && live.party ? `, ${live.party} guests` : "");
    shape.append(title);
    root.append(shape);
    if (table.polygon && table.polygon.length) {
      const cx = table.polygon.reduce((a, p) => a + p[0], 0) / table.polygon.length;
      const cy = table.polygon.reduce((a, p) => a + p[1], 0) / table.polygon.length * h;
      const label = svg("text", { x: cx, y: cy, "text-anchor": "middle", "dominant-baseline": "middle", class: "table-label" });
      label.textContent = `${(STATES[state] || STATES.unknown).icon} ${table.table_id}${live && live.party ? " · " + live.party : ""}`;
      root.append(label);
    }
  }
  box.append(root);
}

function renderLegend() {
  const legend = $("legend");
  for (const [state, look] of Object.entries(STATES)) {
    legend.append(el("span", { class: `chip st-${state}`, text: `${look.icon} ${look.text}` }));
  }
}

/** One card per table, with timers. */
function renderCards() {
  const box = $("tables");
  const { entry } = liveTables();
  box.replaceChildren();
  if (!entry) {
    box.append(el("p", { class: "muted", text: "Waiting for the camera's live state…" }));
    $("tables-updated").textContent = "";
    return;
  }
  const camera = entry.camera;
  if (camera.status !== "live") {
    box.append(el("p", { class: "muted", text: `Camera ${camera.status.replace("_", " ")}.` }));
    return;
  }
  if (!camera.tables.length) {
    box.append(el("p", { class: "muted", text: "No tables found yet: they are discovered automatically." }));
  }
  for (const t of camera.tables) {
    const look = STATES[t.state] || STATES.unknown;
    const card = el("article", { class: `tcard st-${t.state}`, "data-table": t.table });
    card.append(
      el("div", { class: "name" }, el("span", { text: t.table }), el("span", { class: "muted small", text: `${t.party ?? 0}/${t.capacity}` })),
      el("div", { class: "state", text: `${look.icon} ${look.text}` }),
      el("div", { class: "row" }, el("span", { text: "for" }), el("span", { class: "timer-state", text: "" })),
      el("div", { class: "row" }, el("span", { text: "session" }), el("span", { class: "timer-session", text: "" })),
    );
    box.append(card);
  }
  tick();
}

/** Every second: timers count on from the last message. */
function tick() {
  const { entry, byId } = liveTables();
  if (!entry) return;
  const extra = elapsed(entry);
  for (const card of document.querySelectorAll("#tables .tcard")) {
    const t = byId.get(card.dataset.table);
    if (!t) continue;
    card.querySelector(".timer-state").textContent = duration(t.state_seconds + extra);
    let session = null;
    if (t.session_start && entry.camera.timestamp && IN_USE.has(t.state)) {
      session = (Date.parse(entry.camera.timestamp) - Date.parse(t.session_start)) / 1000 + extra;
    }
    card.querySelector(".timer-session").textContent = session == null ? "–" : duration(session);
  }
  const age = Math.round(extra);
  $("tables-updated").textContent = age <= 1 ? "just now" : `updated ${duration(age)} ago`;
}

// ------------------------------------------------------------------ health and history

async function loadHealth() {
  const camera = currentCamera();
  if (!camera) return;
  const rows = await api(`/api/v1/cameras/${encodeURIComponent(camera.camera_id)}/health?pipeline_id=${encodeURIComponent(camera.pipeline_id)}&limit=1`);
  const latest = rows[0];
  const entry = S.live.get(S.current);
  const facts = [
    ["Pipeline", S.linked.get(camera.pipeline_id) ? "connected" : "not connected"],
    ["Camera", latest ? latest.status : (entry && entry.camera.camera_status) || "–"],
    ["Processing", latest && latest.fps != null ? `${latest.fps.toFixed(1)} frames/s` : "–"],
    ["Delay", latest && latest.latency_ms != null ? `${Math.round(latest.latency_ms)} ms per frame` : "–"],
    ["Last live state", entry ? `${duration(elapsed(entry))} ago` : "none yet"],
    ["Last health report", latest ? clock(latest.at) : "–"],
  ];
  $("health").replaceChildren(...facts.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]));
}

async function loadHistory() {
  const camera = currentCamera();
  if (!camera) return;
  const midnight = new Date();
  midnight.setHours(0, 0, 0, 0);
  const since = encodeURIComponent(midnight.toISOString());
  const q = `${cameraQuery(camera)}&from=${since}&limit=5000`;
  const [sessions, hourly, changes] = await Promise.all([
    api(`/api/v1/history/sessions?${q}`),
    api(`/api/v1/history/hourly?${q}`),
    api(`/api/v1/history/state-changes?${q}`),
  ]);
  const stays = sessions.items.filter((s) => s.duration_seconds != null && !s.short).map((s) => s.duration_seconds);
  $("h-sessions").textContent = String(sessions.count);
  $("h-average").textContent = stays.length ? duration(stays.reduce((a, b) => a + b, 0) / stays.length) : "–";
  $("h-longest").textContent = stays.length ? duration(Math.max(...stays)) : "–";
  renderChart(hourly.items);
  const list = $("changes");
  list.replaceChildren();
  for (const c of changes.items.slice(-8).reverse()) {
    const look = STATES[c.to_state] || STATES.unknown;
    list.append(el("li", {},
      el("time", { datetime: c.at, text: clock(c.at) }),
      el("span", { text: c.table_id }),
      el("span", { class: `chip st-${c.to_state}`, text: `${look.icon} ${look.text}` }),
      el("span", { class: "muted", text: c.reason })));
  }
  if (!changes.items.length) list.append(el("li", { class: "muted", text: "No changes today." }));
  $("history-updated").textContent = `as of ${clock(new Date().toISOString())}`;
}

/** Minutes of table use per hour of today (all tables of the camera). */
function renderChart(items) {
  const minutes = new Array(24).fill(0);
  for (const m of items) minutes[new Date(m.hour).getHours()] += m.in_use_seconds / 60;
  const max = Math.max(60, ...minutes);
  const W = 480, H = 150, top = 10, left = 26, bottom = 18, step = (W - left) / 24;
  const plot = H - bottom - top; // the bars' height range
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Minutes of table use per hour today" });
  for (const fraction of [0.5, 1]) {
    const y = top + plot * (1 - fraction);
    root.append(svg("line", { x1: left, x2: W, y1: y, y2: y, class: "grid-line" }));
    const label = svg("text", { x: 0, y: y + 3, class: "axis" });
    label.textContent = `${Math.round(max * fraction)}`;
    root.append(label);
  }
  minutes.forEach((value, hour) => {
    const height = plot * (value / max);
    const bar = svg("rect", { x: left + hour * step + 1, y: H - bottom - height, width: step - 2, height, class: "bar" });
    const title = svg("title");
    title.textContent = `${String(hour).padStart(2, "0")}:00 — ${Math.round(value)} min`;
    bar.append(title);
    root.append(bar);
    if (hour % 3 === 0) {
      const tick = svg("text", { x: left + hour * step, y: H - 4, class: "axis" });
      tick.textContent = String(hour).padStart(2, "0");
      root.append(tick);
    }
  });
  $("chart").replaceChildren(root);
  const busiest = minutes.indexOf(Math.max(...minutes));
  $("chart-summary").textContent = minutes.some((m) => m > 0)
    ? `Table use per hour, in minutes (all tables). Busiest: ${String(busiest).padStart(2, "0")}:00 with ${Math.round(minutes[busiest])} min.`
    : "No table use recorded today yet.";
}

// ------------------------------------------------------------------ alerts (Module 3.14)

const SEVERITY = {
  critical: { icon: "‼", text: "Critical" },
  warning: { icon: "!", text: "Warning" },
};

async function loadAlerts() {
  const alerts = await api("/api/v1/alerts?active=true");
  S.alerts = new Map(alerts.map((a) => [a.id, a]));
  renderAlerts();
}

function canAcknowledge() {
  return S.me && (S.me.roles.includes("admin") || S.me.roles.includes("manager"));
}

function renderAlerts() {
  const list = [...S.alerts.values()].sort((a, b) =>
    (a.severity === b.severity ? 0 : a.severity === "critical" ? -1 : 1) || (a.raised_at < b.raised_at ? 1 : -1));
  const bar = $("alerts");
  bar.classList.toggle("hidden", list.length === 0);
  bar.replaceChildren(...list.map((a) => {
    const look = SEVERITY[a.severity] || SEVERITY.warning;
    const item = el("div", { class: `alert-item sev-${a.severity}${a.acknowledged_at ? " acked" : ""}`, role: "alert" },
      el("span", { class: "sev", text: `${look.icon} ${look.text}` }),
      el("span", { class: "msg", text: a.message }),
      el("time", { class: "muted small", datetime: a.raised_at, text: `since ${clock(a.raised_at)}` }));
    if (a.acknowledged_at) {
      item.append(el("span", { class: "muted small", text: `seen by ${a.acknowledged_by || "?"}` }));
    } else if (canAcknowledge()) {
      const button = el("button", { type: "button", text: "Acknowledge" });
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const updated = await api(`/api/v1/alerts/${a.id}/acknowledge`, { method: "POST" });
          if (updated.active) S.alerts.set(updated.id, updated); else S.alerts.delete(updated.id);
          renderAlerts();
        } catch (e) {
          button.disabled = false;
          button.title = e.message;
        }
      });
      item.append(button);
    }
    return item;
  }));
}

// ------------------------------------------------------------------ users (admin)

async function openUsers() {
  $("users").classList.remove("hidden");
  $("users").scrollIntoView({ behavior: "smooth" });
  await loadUsers();
}

async function loadUsers() {
  const users = await api("/api/v1/users");
  const body = $("users-list");
  body.replaceChildren();
  for (const u of users) {
    const remove = el("button", { type: "button", text: "Remove" });
    remove.disabled = u.user_name === S.me.user_name;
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

start().catch((e) => {
  if (e.message !== "signed out") $("connection").textContent = `Error: ${e.message}`;
});
