// Restaurant monitor, the Live page (Modules 3.13, 3.14; kept to what a restaurant needs at
// a glance in 3.17). Helpers in common.js; the camera address dialog in camera-address.js.
//
// Data: the public API (/api/v1, signed in) for the starting state; SignalR (/hubs/live)
// for live states the moment the pipeline sends them. Timers tick in the page between
// messages; every message corrects them. Everything from the server is inserted as text
// (never as HTML).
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
  renderLegend();

  await loadCameras();
  await loadLive();
  await loadAlerts().catch(() => {});
  connectHub();
  CameraAddress.init(() => loadCameras().catch(() => {})).then(renderToolbar);
  setInterval(tick, 1000);
  setInterval(refreshSnapshot, SNAPSHOT_MS);
  setInterval(() => { if (!S.hubUp) loadLive().catch(() => {}); }, POLL_MS);
  setInterval(() => loadAlerts().catch(() => {}), ALERTS_MS);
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
  const lost = [...S.linked.values()].filter((linked) => !linked).length;
  pill.className = "pill " + (!S.hubUp ? "warn" : lost ? "bad" : "ok");
  pill.textContent = !S.hubUp ? "Reconnecting…" : lost ? "Cameras offline" : "Live";
  pill.title = !S.hubUp ? "Reconnecting to the server" : lost ? "The camera system is not connected" : "Up to date";
}

function renderTabs() {
  const tabs = $("tabs");
  tabs.replaceChildren();
  tabs.classList.toggle("hidden", S.cameras.length < 2);
  renderToolbar();
  for (const c of S.cameras) {
    const k = key(c.pipeline_id, c.camera_id);
    const button = el("button", { type: "button", "aria-selected": String(k === S.current), text: c.name || c.camera_id });
    button.addEventListener("click", () => selectCamera(k));
    tabs.append(button);
  }
}

/** The camera tabs' row: hidden with one camera. */
function renderToolbar() {
  $("tabs").parentElement.classList.toggle("hidden", $("tabs").classList.contains("hidden"));
}

function renderLive() {
  renderSummary();
  renderStatus();
  renderMap();
  renderCards();
}

/** Totals over every camera the user can see. */
function renderSummary() {
  let people = 0, count = 0, capacity = 0, tables = 0, inUse = 0, unknown = 0, cams = 0;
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
      unknown += camera.totals.unknown;
    }
  }
  $("s-people").textContent = cams ? String(people) : "–";
  const percent = capacity ? Math.round((count / capacity) * 100) : null;
  $("s-capacity").textContent = percent == null ? "–" : `${percent} %`;
  $("s-meter-bar").style.width = `${Math.min(100, percent || 0)}%`;
  $("s-meter").className = "meter" + (percent >= 100 ? " full" : percent >= 90 ? " high" : "");
  $("s-meter").setAttribute("aria-label", percent == null ? "unknown" : `${percent} percent of the seats`);
  $("s-inuse").replaceChildren(...(cams ? [String(inUse), el("span", { class: "of", text: `/ ${tables}` })] : ["–"]));
  $("s-free").textContent = cams ? String(Math.max(0, tables - inUse - unknown)) : "–";
}

function renderVideo(camera) {
  const box = $("video");
  box.replaceChildren();
  const img = el("img", { alt: `Live video of ${camera.name || camera.camera_id}` });
  img.addEventListener("error", () => {
    box.replaceChildren(el("div", { class: "msg" }, el("strong", { text: "No video right now" }),
      el("span", { text: "The camera may be off or reconnecting." })));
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
    box.append(el("p", { class: "empty-note", text: camera ? "No tables yet. They are found by themselves after a while." : "" }));
    return;
  }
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

/** One row per table: its state in words, how many guests, and for how long. */
function renderCards() {
  const box = $("tables");
  const { entry } = liveTables();
  box.replaceChildren();
  if (!entry) {
    box.append(el("p", { class: "empty-note", text: "Waiting for the camera…" }));
    return;
  }
  const camera = entry.camera;
  if (camera.status !== "live") {
    box.append(el("p", { class: "empty-note", text: "This camera is not sending a picture right now." }));
    return;
  }
  if (!camera.tables.length) {
    box.append(el("p", { class: "empty-note", text: "No tables yet. They are found by themselves after a while." }));
  }
  for (const t of camera.tables) {
    const look = STATES[t.state] || STATES.unknown;
    const guests = IN_USE.has(t.state) && t.party ? ` · ${t.party} ${t.party === 1 ? "guest" : "guests"}` : "";
    const card = el("article", { class: `tcard st-${t.state}`, "data-table": t.table },
      el("div", {}, el("div", { class: "name", text: t.table }),
        el("div", { class: "state" }, el("b", { text: `${look.icon} ${look.text}` }), guests)),
      el("div", { class: "when", text: "" }));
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
    let seconds = t.state_seconds + extra; // in use: since the guests sat down
    if (t.session_start && entry.camera.timestamp && IN_USE.has(t.state)) {
      seconds = (Date.parse(entry.camera.timestamp) - Date.parse(t.session_start)) / 1000 + extra;
    }
    card.querySelector(".when").textContent = t.state === "unknown" ? "" : duration(seconds);
  }
}

// ------------------------------------------------------------------ alerts (Module 3.14)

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
    const item = el("div", { class: `alert-item sev-${a.severity}${a.acknowledged_at ? " acked" : ""}`, role: "alert" },
      el("span", { class: "sr-only", text: a.severity === "critical" ? "Urgent: " : "Note: " }), // the dot's meaning
      el("span", { class: "msg", text: a.message }),
      el("time", { datetime: a.raised_at, text: `since ${clock(a.raised_at)}` }));
    if (a.acknowledged_at) {
      item.append(el("span", { class: "muted small", text: `seen by ${a.acknowledged_by || "?"}` }));
    } else if (canAcknowledge()) {
      const button = el("button", { type: "button", class: "sm", text: "Got it" });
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

start().catch((e) => {
  if (e.message !== "signed out") $("connection").textContent = `Error: ${e.message}`;
});
