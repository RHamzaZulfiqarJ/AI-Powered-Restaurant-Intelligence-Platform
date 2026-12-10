// Layout editor (Module 3.15). Edits a copy of the camera's layout in the page; Save sends
// it to the pipeline (command set_layout_override), which checks it and uses it at once.
// The page then waits until the live state reports the new layout. Helpers in common.js,
// layout logic in layout-model.js.
"use strict";

const M = window.LayoutModel;
const IN_USE_WAIT_MS = 30_000;
const NUDGE = 1 / 640; // one step of the arrow keys (Shift: ten)

const E = {
  me: null,
  cameras: [],
  camera: null,        // { pipeline_id, camera_id, name }
  server: null,        // GET /cameras/{id}/layout
  layout: null,        // the working copy
  savedJson: "",       // the layout as loaded or saved (to know about unsaved changes)
  selection: null,     // { kind: "table" | "seat" | "zone", id }
  vertex: null,        // index of the selected corner, if any
  tool: "select",
  undo: [],
  redo: [],
  picture: null,       // URL of the camera picture
  drag: null,
  busy: false,
};

const canvas = $("canvas");
const editable = () => !!(E.server && E.server.can_edit);
const dirty = () => E.layout != null && JSON.stringify(E.layout) !== E.savedJson;
/** The picture's size in pixels: the canvas draws in these units (stroke widths and text
 * then have ordinary sizes; in 0..1 units the browser's hit tests became very slow). */
const size = () => {
  const r = E.layout && E.layout.reference;
  return r && r.width > 0 && r.height > 0 ? [r.width, r.height] : [1280, 720];
};
const cameraQuery = (c) => `pipeline_id=${encodeURIComponent(c.pipeline_id)}`;

// ------------------------------------------------------------------ start

async function start() {
  E.me = await api("/api/v1/auth/me");
  $("who").textContent = `${E.me.user_name} · ${E.me.roles.join(", ")}`;
  $("signout").addEventListener("click", async () => {
    try { await api("/api/v1/auth/logout", { method: "POST" }); } finally { location.href = "/login.html"; }
  });
  E.cameras = await api("/api/v1/cameras");
  const select = $("camera");
  for (const c of E.cameras) {
    select.append(el("option", { value: `${c.pipeline_id}/${c.camera_id}`, text: c.name || c.camera_id }));
  }
  select.classList.toggle("hidden", E.cameras.length < 2);
  select.addEventListener("change", () => {
    if (dirty() && !confirm("Leave the unsaved changes?")) {
      select.value = `${E.camera.pipeline_id}/${E.camera.camera_id}`;
      return;
    }
    openCamera(select.value).catch(showError);
  });

  for (const b of document.querySelectorAll(".tool")) b.addEventListener("click", () => setTool(b.dataset.tool));
  $("undo").addEventListener("click", undo);
  $("redo").addEventListener("click", redo);
  $("show-auto").addEventListener("change", render);
  $("save").addEventListener("click", () => save().catch(showError));
  $("discard").addEventListener("click", () => openCamera(currentKey()).catch(showError));
  $("picture").addEventListener("click", () => { closeMenu(); loadPicture(true).catch(showError); });
  confirmable($("to-auto"), () => command("clear_layout_override", {}, "Back to the automatic layout"));
  confirmable($("redetect"), () => command("reset_auto_layout", {}, "Tables are being found again"));
  canvas.addEventListener("pointerdown", pointerDown);
  canvas.addEventListener("dragstart", (e) => e.preventDefault()); // no native drag of the picture
  canvas.addEventListener("pointermove", pointerMove);
  canvas.addEventListener("pointerup", pointerUp);
  canvas.addEventListener("pointercancel", pointerUp);
  document.addEventListener("keydown", keyDown);
  window.addEventListener("resize", render);
  window.addEventListener("beforeunload", (e) => { if (dirty()) e.preventDefault(); });

  if (!E.cameras.length) {
    setStatus("No cameras yet. They appear when a pipeline of your branches connects.");
    return;
  }
  const wanted = new URLSearchParams(location.search).get("camera") || recall("editor.camera");
  const first = E.cameras.find((c) => `${c.pipeline_id}/${c.camera_id}` === wanted) || E.cameras[0];
  select.value = `${first.pipeline_id}/${first.camera_id}`;
  await openCamera(select.value);
}

const currentKey = () => `${E.camera.pipeline_id}/${E.camera.camera_id}`;

async function openCamera(k) {
  E.camera = E.cameras.find((c) => `${c.pipeline_id}/${c.camera_id}` === k);
  remember("editor.camera", k);
  await loadLayout();
  await loadPicture(false);
}

const fetchLayout = () =>
  api(`/api/v1/cameras/${encodeURIComponent(E.camera.camera_id)}/layout?${cameraQuery(E.camera)}`);

async function loadLayout() {
  useLayout(await fetchLayout());
}

function useLayout(server) {
  const c = E.camera;
  E.server = server;
  const current = E.server.current && E.server.current.layout;
  E.layout = current ? M.clone(current) : {
    version: 1, camera_id: c.camera_id, reference: { width: 1280, height: 720, source: "server editor" },
    created_at: null, author: "", notes: "", tables: [], zones: [],
  };
  E.layout.tables = E.layout.tables || [];
  E.layout.zones = E.layout.zones || [];
  E.savedJson = JSON.stringify(E.layout);
  E.undo = [];
  E.redo = [];
  E.selection = null;
  E.vertex = null;
  $("view-only").classList.toggle("hidden", editable());
  for (const id of ["save", "discard", "undo", "redo", "to-auto", "redetect"]) $(id).disabled = !editable();
  for (const b of document.querySelectorAll(".tool")) b.disabled = !editable() && b.dataset.tool !== "select";
  $("redetect").disabled = !editable() || (E.server.current && E.server.current.source !== "automatic");
  $("redetect").title = $("redetect").disabled && editable() ? "Only for a layout found automatically" : "";
  render();
}

/** The live snapshot (faces blurred); without video, operators ask the pipeline for a picture. */
async function loadPicture(fresh) {
  const c = E.camera;
  const url = `/video/${encodeURIComponent(c.camera_id)}/snapshot.jpg?${cameraQuery(c)}&t=${Date.now()}`;
  const ok = !fresh && await new Promise((resolve) => {
    const probe = new Image();
    probe.onload = () => resolve(true);
    probe.onerror = () => resolve(false);
    probe.src = url;
  });
  if (ok) {
    E.picture = url;
  } else if (editable()) {
    setStatus("Asking the camera for a picture…");
    const answer = await api(`/api/v1/cameras/${encodeURIComponent(c.camera_id)}/commands?${cameraQuery(c)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "reference_picture", args: { clean: true } }),
    });
    if (answer.status === "done") {
      E.picture = `data:image/jpeg;base64,${answer.result.jpeg_base64}`;
      setStatus("");
    } else {
      E.picture = null;
      setStatus(`No picture: ${answer.message || answer.code}`);
    }
  } else {
    E.picture = null;
  }
  render();
}

// ------------------------------------------------------------------ changes and undo

function change(fn) {
  E.undo.push(JSON.stringify(E.layout));
  if (E.undo.length > 200) E.undo.shift();
  E.redo = [];
  fn(E.layout);
  render();
}

function undo() {
  if (!E.undo.length) return;
  E.redo.push(JSON.stringify(E.layout));
  E.layout = JSON.parse(E.undo.pop());
  keepSelection();
  render();
}

function redo() {
  if (!E.redo.length) return;
  E.undo.push(JSON.stringify(E.layout));
  E.layout = JSON.parse(E.redo.pop());
  keepSelection();
  render();
}

function keepSelection() {
  if (E.selection && !find(E.selection)) E.selection = null;
  E.vertex = null;
}

function find(sel, layout = E.layout) {
  if (!sel) return null;
  if (sel.kind === "table") return layout.tables.find((t) => t.id === sel.id) || null;
  if (sel.kind === "zone") return layout.zones.find((z) => z.id === sel.id) || null;
  for (const t of layout.tables) {
    const s = (t.seats || []).find((x) => x.id === sel.id);
    if (s) return s;
  }
  return null;
}

const tableOf = (seatId) => E.layout.tables.find((t) => (t.seats || []).some((s) => s.id === seatId));

function select(sel, vertex = null) {
  E.selection = sel;
  E.vertex = vertex;
  render();
}

function setTool(tool) {
  if (!editable() && tool !== "select") return;
  E.tool = tool;
  for (const b of document.querySelectorAll(".tool")) b.setAttribute("aria-pressed", String(b.dataset.tool === tool));
  canvas.classList.toggle("drawing", tool !== "select");
  $("hint").textContent = tool === "select"
    ? "Click a table to select it, click again for one of its seats. Drag to move; drag a corner to reshape; drag a ＋ to add a corner; Delete removes; arrow keys nudge."
    : `Drag on the picture to draw a ${tool}. Esc to stop.`;
}

function deleteSelection() {
  const sel = E.selection;
  if (!sel || !editable()) return;
  const item = find(sel);
  if (E.vertex != null && item && item.polygon.length > 3) {
    const i = E.vertex;
    change(() => item.polygon.splice(i, 1));
    E.vertex = null;
    render();
    return;
  }
  if (sel.kind === "seat") {
    const table = tableOf(sel.id);
    if (table.seats.length === 1) return setStatus("A table needs at least one seat.");
    change(() => { table.seats = table.seats.filter((s) => s.id !== sel.id); });
  } else if (sel.kind === "table") {
    change((l) => { l.tables = l.tables.filter((t) => t.id !== sel.id); });
  } else {
    change((l) => { l.zones = l.zones.filter((z) => z.id !== sel.id); });
  }
  select(null);
}

// ------------------------------------------------------------------ pointer and keys

function toPoint(event) {
  const m = canvas.getScreenCTM().inverse();
  const p = new DOMPoint(event.clientX, event.clientY).matrixTransform(m);
  const [w, h] = size();
  return [Math.min(1, Math.max(0, p.x / w)), Math.min(1, Math.max(0, p.y / h))];
}

function pointerDown(event) {
  if (!E.layout || event.button > 0) return;
  canvas.focus({ preventScroll: true });
  const target = event.target.closest("[data-kind], [data-vertex], [data-mid]");
  const at = toPoint(event);
  try { canvas.setPointerCapture(event.pointerId); } catch { /* not a live pointer */ }
  event.preventDefault();

  if (E.tool !== "select") {
    E.drag = { mode: "draw", from: at, to: at };
    return;
  }
  if (target && target.dataset.vertex != null && editable()) {
    E.vertex = Number(target.dataset.vertex);
    E.drag = { mode: "vertex", from: at, before: JSON.stringify(E.layout), moved: false };
    render();
    return;
  }
  if (target && target.dataset.mid != null && editable()) {
    const i = Number(target.dataset.mid);
    const item = find(E.selection);
    const before = JSON.stringify(E.layout);
    item.polygon.splice(i + 1, 0, at.map((v) => Math.round(v * 1e5) / 1e5));
    E.vertex = i + 1;
    E.drag = { mode: "vertex", from: at, before, moved: true };
    render();
    return;
  }
  if (target && target.dataset.kind) {
    let sel = { kind: target.dataset.kind, id: target.dataset.id };
    if (sel.kind === "seat") {
      // seats cover their table: the first click takes the table, a click inside the selected table a seat
      const table = tableOf(sel.id);
      const inside = E.selection && (E.selection.id === table.id
        || (E.selection.kind === "seat" && tableOf(E.selection.id) === table));
      if (!inside) sel = { kind: "table", id: table.id };
    }
    E.selection = sel;
    E.vertex = null;
    E.drag = editable() ? { mode: "move", from: at, last: at, before: JSON.stringify(E.layout), moved: false } : null;
    render();
    return;
  }
  E.drag = null;
  select(null);
}

function pointerMove(event) {
  const d = E.drag;
  if (!d) return;
  const at = toPoint(event);
  if (d.mode === "draw") {
    d.to = at;
    render();
    return;
  }
  const item = find(E.selection);
  if (!item) return;
  if (d.mode === "vertex") {
    item.polygon[E.vertex] = at.map((v) => Math.round(v * 1e5) / 1e5);
    d.moved = true;
  } else if (d.mode === "move") {
    const polys = moving(item);
    const [dx, dy] = M.limitMove(polys, at[0] - d.last[0], at[1] - d.last[1]);
    if (dx === 0 && dy === 0) return;
    moveItem(item, dx, dy);
    d.last = [d.last[0] + dx, d.last[1] + dy];
    d.moved = true;
  }
  render();
}

function pointerUp(event) {
  const d = E.drag;
  E.drag = null;
  if (canvas.hasPointerCapture(event.pointerId)) canvas.releasePointerCapture(event.pointerId);
  if (!d) return;
  if (d.mode === "draw") {
    const [x0, y0] = d.from, [x1, y1] = d.to;
    if (Math.abs(x1 - x0) < 0.01 || Math.abs(y1 - y0) < 0.01) { render(); return; } // a click, not a shape
    const polygon = M.rect(x0, y0, x1, y1);
    if (E.tool === "table") {
      const id = M.nextId(E.layout, "T");
      change((l) => l.tables.push({ id, label: "", group: null, polygon, tabletop: null, seats: M.makeSeats(id, polygon, 4) }));
      setTool("select");
      select({ kind: "table", id });
    } else {
      const id = M.nextId(E.layout, "Z");
      change((l) => l.zones.push({ id, kind: "walkway", label: "", polygon }));
      setTool("select");
      select({ kind: "zone", id });
    }
    return;
  }
  if (d.moved) { // one undo step for the whole drag
    E.undo.push(d.before);
    E.redo = [];
  }
  render();
}

/** What moves with an item: a table takes its seats and tabletop along. */
function moving(item) {
  return [item.polygon, item.tabletop, ...((item.seats || []).map((s) => s.polygon))].filter(Boolean);
}

function moveItem(item, dx, dy) {
  item.polygon = M.shift(item.polygon, dx, dy);
  if (item.tabletop) item.tabletop = M.shift(item.tabletop, dx, dy);
  for (const s of item.seats || []) s.polygon = M.shift(s.polygon, dx, dy);
}

function keyDown(event) {
  const typing = event.target.closest("input, select, textarea");
  const mod = event.ctrlKey || event.metaKey;
  if (mod && event.key.toLowerCase() === "s") {
    event.preventDefault();
    if (editable()) save().catch(showError);
    return;
  }
  if (typing) return;
  if (mod && event.key.toLowerCase() === "z") { event.preventDefault(); (event.shiftKey ? redo : undo)(); return; }
  if (mod && event.key.toLowerCase() === "y") { event.preventDefault(); redo(); return; }
  if (mod) return;
  const k = event.key;
  if (k === "Escape") { setTool("select"); select(null); return; }
  if (k === "v" || k === "V") return setTool("select");
  if (k === "t" || k === "T") return setTool("table");
  if (k === "z" || k === "Z") return setTool("zone");
  if ((k === "Delete" || k === "Backspace") && E.selection) { event.preventDefault(); deleteSelection(); return; }
  const arrows = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  if (arrows[k] && E.selection && editable()) {
    event.preventDefault();
    const step = NUDGE * (event.shiftKey ? 10 : 1);
    const item = find(E.selection);
    if (E.vertex != null) {
      const [x, y] = item.polygon[E.vertex];
      change(() => {
        item.polygon[E.vertex] = [Math.min(1, Math.max(0, x + arrows[k][0] * step)), Math.min(1, Math.max(0, y + arrows[k][1] * step))];
      });
    } else {
      const [dx, dy] = M.limitMove(moving(item), arrows[k][0] * step, arrows[k][1] * step);
      change(() => moveItem(item, dx, dy));
    }
  }
}

// ------------------------------------------------------------------ drawing

function render() {
  if (!E.layout) return;
  const [w, h] = size();
  canvas.setAttribute("viewBox", `0 0 ${w} ${h}`);
  const scale = w / Math.max(1, canvas.clientWidth || 800); // one screen pixel in picture pixels
  const pts = (poly) => poly.map(([x, y]) => `${x * w},${y * h}`).join(" ");
  const nodes = [];

  if (E.picture) {
    nodes.push(svg("image", { href: E.picture, x: 0, y: 0, width: w, height: h, preserveAspectRatio: "none", class: "picture" }));
  } else {
    nodes.push(svg("rect", { x: 0, y: 0, width: w, height: h, class: "no-picture" }));
  }
  if ($("show-auto").checked && E.server.automatic) {
    for (const t of E.server.automatic.layout.tables || []) {
      nodes.push(svg("polygon", { points: pts(t.polygon), class: "auto-outline" }));
    }
  }
  const problems = M.validate(E.layout);
  const bad = new Set(problems.map((p) => p.id));
  const sel = E.selection;

  for (const z of E.layout.zones) {
    nodes.push(shape("zone", z, `zone kind-${z.kind}`, pts, bad));
  }
  for (const t of E.layout.tables) {
    nodes.push(shape("table", t, "table", pts, bad));
    for (const s of t.seats || []) nodes.push(shape("seat", s, "seat", pts, bad));
    const b = M.bbox(t.polygon);
    const label = svg("text", {
      x: ((b.x0 + b.x1) / 2) * w, y: ((b.y0 + b.y1) / 2) * h, class: "label", "font-size": 14 * scale, "stroke-width": 3 * scale,
    });
    label.textContent = t.label && t.label !== t.id ? `${t.id} · ${t.label}` : t.id;
    nodes.push(label);
  }
  const item = find(sel);
  if (item && editable()) { // corner and ＋ handles of the selection
    const poly = item.polygon;
    poly.forEach(([x, y], i) => {
      const [nx, ny] = poly[(i + 1) % poly.length];
      nodes.push(svg("circle", { cx: ((x + nx) / 2) * w, cy: ((y + ny) / 2) * h, r: 5 * scale, class: "mid", "data-mid": i }));
    });
    poly.forEach(([x, y], i) => {
      nodes.push(svg("circle", {
        cx: x * w, cy: y * h, r: 7 * scale, "data-vertex": i, class: i === E.vertex ? "vertex on" : "vertex",
      }));
    });
  }
  if (E.drag && E.drag.mode === "draw") {
    const [x0, y0] = E.drag.from, [x1, y1] = E.drag.to;
    nodes.push(svg("rect", {
      x: Math.min(x0, x1) * w, y: Math.min(y0, y1) * h, width: Math.abs(x1 - x0) * w, height: Math.abs(y1 - y0) * h,
      class: `drawing-${E.tool}`,
    }));
  }
  canvas.replaceChildren(...nodes);
  renderPanel(problems);
  renderStatus(problems);
}

function shape(kind, item, cls, pts, bad) {
  const selected = E.selection && E.selection.kind === kind && E.selection.id === item.id;
  const classes = [cls, selected ? "selected" : "", bad.has(item.id) ? "bad" : ""].filter(Boolean).join(" ");
  const node = svg("polygon", { points: pts(item.polygon), class: classes, "data-kind": kind, "data-id": item.id });
  const title = svg("title");
  title.textContent = kind === "zone" ? `Zone ${item.id} (${item.kind})` : `${kind === "table" ? "Table" : "Seat"} ${item.id}`;
  node.append(title);
  return node;
}

function renderStatus(problems) {
  if (E.busy) return;
  const changed = dirty();
  $("save").disabled = !editable() || !changed || problems.length > 0 || E.busy;
  $("discard").disabled = !editable() || !changed;
  $("undo").disabled = !editable() || !E.undo.length;
  $("redo").disabled = !editable() || !E.redo.length;
  if (problems.length) setStatus(`${problems.length} problem${problems.length > 1 ? "s" : ""} to fix before saving`, "bad");
  else if (changed) setStatus("Unsaved changes", "warn");
  else if (!$("status").dataset.keep) setStatus("");
}

function setStatus(text, tone = "", keep = false) {
  const s = $("status");
  s.textContent = text;
  s.className = `save-status ${tone}`;
  if (keep) s.dataset.keep = "1"; else delete s.dataset.keep;
}

// ------------------------------------------------------------------ the panel

function field(label, input, help) {
  return el("label", { class: "field" }, el("span", { text: label }), input, ...(help ? [el("small", { class: "muted", text: help })] : []));
}

function input(value, onCommit, attrs = {}) {
  const node = el("input", { value: value == null ? "" : String(value), ...attrs });
  node.disabled = !editable();
  node.addEventListener("change", () => onCommit(node.value.trim(), node));
  return node;
}

function chooser(options, value, onCommit) {
  const node = el("select", {});
  for (const o of options) node.append(el("option", { value: o, text: o.replace("_", " ") }));
  node.value = value;
  node.disabled = !editable();
  node.addEventListener("change", () => onCommit(node.value));
  return node;
}

function renderPanel(problems) {
  const panel = $("panel");
  const sel = E.selection;
  const item = find(sel);
  const parts = [];
  if (!item) {
    parts.push(...overview(problems));
  } else if (sel.kind === "table") {
    parts.push(...tablePanel(item, problems));
  } else if (sel.kind === "seat") {
    parts.push(...seatPanel(item, problems));
  } else {
    parts.push(...zonePanel(item, problems));
  }
  // keep the focus where the user is typing: only redraw when nothing in the panel has focus
  if (panel.contains(document.activeElement) && document.activeElement.tagName !== "BUTTON") return;
  panel.replaceChildren(...parts);
}

function heading(text, back = false) {
  const h = el("h2", {}, el("span", { text }));
  if (back) {
    const b = el("button", { type: "button", class: "link", text: "All tables" });
    b.addEventListener("click", () => select(null));
    h.append(b);
  }
  return h;
}

function problemList(problems, filter) {
  const mine = problems.filter(filter);
  if (!mine.length) return [];
  return [el("ul", { class: "problems", role: "alert" }, ...mine.map((p) => el("li", { text: p.message })))];
}

function overview(problems) {
  const s = E.server;
  const source = s.current ? (s.current.source === "automatic" ? "Found automatically" : "Edited") : "No layout yet";
  const facts = el("dl", { class: "facts" },
    el("dt", { text: "Layout" }), el("dd", { text: source }),
    el("dt", { text: "Tables" }), el("dd", { text: String(E.layout.tables.length) }),
    el("dt", { text: "Seats" }), el("dd", { text: String(E.layout.tables.reduce((n, t) => n + (t.seats || []).length, 0)) }),
    el("dt", { text: "Zones" }), el("dd", { text: String(E.layout.zones.length) }));
  const list = el("ul", { class: "items" });
  for (const t of E.layout.tables) list.append(itemButton({ kind: "table", id: t.id }, t.id, `${t.capacity ?? (t.seats || []).length} seats${t.label && t.label !== t.id ? " · " + t.label : ""}`));
  for (const z of E.layout.zones) list.append(itemButton({ kind: "zone", id: z.id }, z.id, z.kind.replace("_", " ")));
  if (!list.children.length) list.append(el("li", { class: "muted", text: "Nothing yet. Choose + Table and drag on the picture." }));
  const history = el("ul", { class: "history" });
  for (const c of s.changes) {
    const what = { set_layout_override: "Saved", clear_layout_override: "Back to automatic", reset_auto_layout: "Re-detected" }[c.command] || c.command;
    history.append(el("li", {},
      el("span", { text: `${what} by ${c.user || "?"}` }),
      el("time", { class: "muted small", datetime: c.at, text: new Date(c.at).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) }),
      ...(c.status === "done" ? [] : [el("span", { class: "bad small", text: `${c.status}: ${c.message || c.code || ""}` })])));
  }
  if (!s.changes.length) history.append(el("li", { class: "muted", text: "No changes from here yet." }));
  return [heading(E.camera.name || E.camera.camera_id), facts,
    ...problemList(problems, () => true),
    el("h3", { text: "Tables and zones" }), list,
    el("h3", { text: "Changes" }), history];
}

function itemButton(sel, name, detail) {
  const b = el("button", { type: "button", class: "item" }, el("strong", { text: name }), el("span", { class: "muted small", text: detail }));
  b.addEventListener("click", () => select(sel));
  return el("li", {}, b);
}

function tablePanel(t, problems) {
  const seatCount = (t.seats || []).length;
  const idInput = input(t.id, (v, node) => {
    if (v === t.id) return;
    if (M.allIds(E.layout).includes(v)) { node.value = t.id; return setStatus(`"${v}" is already used.`, "bad"); }
    change(() => M.renameTable(t, v));
    E.selection = { kind: "table", id: v };
    render();
  }, { autocomplete: "off", spellcheck: "false" });
  const label = input(t.label, (v) => change(() => { t.label = v; }), { autocomplete: "off" });
  const group = input(t.group, (v) => change(() => { t.group = v || null; }), { autocomplete: "off", placeholder: "none" });
  const capacity = input(t.capacity, (v) => change(() => { t.capacity = v === "" ? null : Number(v); }),
    { type: "number", min: "1", step: "1", placeholder: String(seatCount) });

  const stepper = el("div", { class: "stepper" });
  const minus = el("button", { type: "button", text: "−", "aria-label": "One seat fewer" });
  const plus = el("button", { type: "button", text: "+", "aria-label": "One seat more" });
  const count = el("output", { text: String(seatCount), "aria-live": "polite" });
  minus.disabled = !editable() || seatCount <= 1;
  plus.disabled = !editable() || seatCount >= 20;
  const reseat = (n) => change(() => { t.seats = M.makeSeats(t.id, t.polygon, n, (t.seats[0] || {}).type || "chair"); });
  minus.addEventListener("click", () => reseat(seatCount - 1));
  plus.addEventListener("click", () => reseat(seatCount + 1));
  stepper.append(minus, count, plus);

  const types = [...new Set((t.seats || []).map((s) => s.type))];
  const seatType = chooser(M.SEAT_TYPES, types.length === 1 ? types[0] : "chair",
    (v) => change(() => { for (const s of t.seats) s.type = v; }));

  const seatList = el("ul", { class: "items compact" });
  for (const s of t.seats || []) seatList.append(itemButton({ kind: "seat", id: s.id }, s.id, s.type.replace("_", " ")));

  const remove = el("button", { type: "button", class: "danger", text: "Delete table" });
  remove.disabled = !editable();
  remove.addEventListener("click", deleteSelection);
  return [heading(`Table ${t.id}`, true),
    ...problemList(problems, (p) => p.id === t.id || (t.seats || []).some((s) => s.id === p.id)),
    field("ID", idInput, "Used in reports and alerts"),
    field("Name on the dashboard", label),
    field("Group", group, "Tables that can be joined share a group"),
    field("Capacity", capacity, `Empty = number of seats (${seatCount})`),
    field("Seats", stepper, "Changing the number places the seats again"),
    field("Seat type", seatType, types.length > 1 ? "Mixed: choosing one sets all" : ""),
    el("h3", { text: "Seats" }), seatList, remove];
}

function seatPanel(s, problems) {
  const table = tableOf(s.id);
  const back = el("button", { type: "button", class: "link", text: `Table ${table.id}` });
  back.addEventListener("click", () => select({ kind: "table", id: table.id }));
  const type = chooser(M.SEAT_TYPES, s.type, (v) => change(() => { s.type = v; }));
  const remove = el("button", { type: "button", class: "danger", text: "Delete seat" });
  remove.disabled = !editable() || table.seats.length <= 1;
  remove.addEventListener("click", deleteSelection);
  return [heading(`Seat ${s.id}`, true), el("p", {}, el("span", { class: "muted", text: "Part of " }), back),
    ...problemList(problems, (p) => p.id === s.id),
    field("Type", type), el("p", { class: "muted small", text: "The seat's area is where a seated person's position falls. Drag its corners to fit." }),
    remove];
}

function zonePanel(z, problems) {
  const idInput = input(z.id, (v, node) => {
    if (v === z.id) return;
    if (M.allIds(E.layout).includes(v)) { node.value = z.id; return setStatus(`"${v}" is already used.`, "bad"); }
    change(() => { z.id = v; });
    E.selection = { kind: "zone", id: v };
    render();
  }, { autocomplete: "off", spellcheck: "false" });
  const kind = chooser(M.ZONE_KINDS, z.kind, (v) => change(() => { z.kind = v; }));
  const label = input(z.label, (v) => change(() => { z.label = v; }), { autocomplete: "off" });
  const remove = el("button", { type: "button", class: "danger", text: "Delete zone" });
  remove.disabled = !editable();
  remove.addEventListener("click", deleteSelection);
  const help = { walkway: "People here are passing, never seated guests", staff_only: "Staff areas: behind the bar, the kitchen door", ignore: "Windows, mirrors, screens: people seen here are ignored" };
  return [heading(`Zone ${z.id}`, true), ...problemList(problems, (p) => p.id === z.id),
    field("ID", idInput), field("Kind", kind, help[z.kind]), field("Name", label), remove];
}

// ------------------------------------------------------------------ saving and commands

async function command(name, args, doing) {
  const c = E.camera;
  E.busy = true;
  setStatus(`${doing}…`);
  try {
    const answer = await api(`/api/v1/cameras/${encodeURIComponent(c.camera_id)}/commands?${cameraQuery(c)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, args }),
    });
    if (answer.status !== "done") {
      E.busy = false;
      setStatus(`Refused by the pipeline: ${answer.message || answer.code}`, "bad", true);
      return null;
    }
    return answer.result || {};
  } finally {
    E.busy = false;
  }
}

async function save() {
  const problems = M.validate(E.layout);
  if (problems.length) { select(null); return; }
  const layout = M.clone(E.layout);
  layout.author = E.me.user_name;
  layout.created_at = new Date().toISOString();
  layout.reference = { ...layout.reference, source: "server editor" };
  $("save").disabled = true;
  const result = await command("set_layout_override", { layout }, "Checking");
  if (!result) { render(); return; }
  E.savedJson = JSON.stringify(E.layout);
  await waitUntilInUse(result.layout_hash, "Saved");
}

/** Wait until the live state reports the new layout and its version is stored, then show it. */
async function waitUntilInUse(hash, done) {
  const c = E.camera;
  setStatus(`${done} · waiting for the pipeline to use it…`, "", true);
  const deadline = Date.now() + IN_USE_WAIT_MS;
  while (Date.now() < deadline) {
    const live = await api(`/api/v1/live?camera_id=${encodeURIComponent(c.camera_id)}`);
    const cam = live.cameras.find((x) => x.pipeline_id === c.pipeline_id);
    if (cam && (!hash || cam.layout_hash === hash)) {
      const server = await fetchLayout(); // the version's event can arrive just after the live state
      if (!hash || (server.current && server.current.layout_hash === hash)) {
        useLayout(server);
        setStatus(`${done} · in use ✓`, "ok", true);
        return;
      }
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  await loadLayout();
  setStatus(`${done}. The pipeline has not reported it in use yet: is the camera running?`, "warn", true);
}

/** A button that asks once more, in place ("Sure? …"), instead of a dialog. */
function confirmable(button, action) {
  const text = button.textContent;
  let armed = null;
  button.addEventListener("click", async () => {
    if (!armed) {
      button.textContent = button.dataset.confirm;
      button.classList.add("armed");
      armed = setTimeout(() => { button.textContent = text; button.classList.remove("armed"); armed = null; }, 4000);
      return;
    }
    clearTimeout(armed);
    armed = null;
    button.textContent = text;
    button.classList.remove("armed");
    closeMenu();
    if (dirty() && !confirm("Leave the unsaved changes?")) return;
    try {
      const result = await action();
      if (result) await waitUntilInUse(result.layout_hash || null, "Done");
    } catch (e) {
      showError(e);
    }
  });
}

function closeMenu() {
  document.querySelector("details.more").removeAttribute("open");
}

function showError(e) {
  if (e && e.message !== "signed out") setStatus(`Error: ${e.message}`, "bad", true);
}

start().catch(showError);
